#!/usr/bin/env python
import argparse
import html
import json
import os
import re
from tqdm import tqdm
import nks
from rsanu2 import rsanu2, symbol_font
import slob

# Per-entry Symbol-font overrides (doc/symbolfont.md: the two documented
# per-entry exceptions).  Merged over the base symbol_font table so only the
# overridden source glyph changes target and every other glyph maps normally:
#   entry 45303 'гриз' (Grieß): the Symbol 'b' glyph would be \u03b2 (b) -> \u00df (ß)
#   entry 146931 'лазам' (lazım): the Symbol 'i' glyph would be \u03b9 (i) -> \u0131 (ı, dotless i)
SYM_OVERRIDES = {
    # Keys are ordinals (str.translate expects int keys, like str.maketrans):
    45303: {ord('b'): '\u00df'},   # 'b' -> \u00df (U+00DF, LATIN SMALL LETTER SHARP S) — Grie\u0449
    146931: {ord('i'): '\u0131'},  # 'i' -> \u0131 (U+0131, LATIN SMALL LETTER DOTLESS I) — laz\u0131m
}
from selectolax.lexbor import LexborHTMLParser

# The searchable index lives in the slot table that the header points to:
#   offset 108 -> table start (word pointers), offset 112 -> table end
# (offset 100 is the raw HTML-data region, not the index -- a common misread.)
IND = 108
STRIDE = 10  # per slot: [xor][word_ptr][xor][record_ptr]


def transform(body, entry=None):
	"""Convert a <BODY> record to a bare <p>… slob blob (selectolax).

	Tag unwrap (tag dropped, text kept):
	  <a href=_msoanchor_N> (Word track-change bookmark links),
	  <h1> (section markers).
	Tag rename:
	  class="style1" -> <sup>, class="style2" -> <i>, class="style3" -> <b>
	  mso-bidi-font-style:italic -> <i>, mso-bidi-font-weight:bold -> <b>
	Lang:
	  lang= and mso-ansi-language both normalized to ISO-639-1 lang= (SR-CYR/SR
	  -> sr, RU -> ru, HR -> hr, TR -> tr, EL -> el, BG -> bg, EN-US -> en).
	Stripped presentation:
	  class (all Mso* / fr* / MsoBodyText* / etc.), FONT-SIZE, MARGIN-RIGHT,
	  FONT-FAMILY {rsanu2, Times New Roman, OliveraRas, TNRa01, Arial Narrow},
	  mso-ansi-language, plus margin/layout-grid-mode/text-align/text-indent/
	  mso-bidi-font-size/letter-spacing/mso-bookmark/mso-prop-change/
	  margin-left/font-style/mso-bidi-font-style/mso-bidi-font-weight.
	  text-transform:uppercase are kept.
	Content:
	  RSANU2 spans translate ALL child text (nested tags preserved).
	  Wingdings '?' -> <sup>+</sup>.
	  <sup>0</sup>/<sup>°</sup> -> ° (tag dropped); other <sup> left as-is.
	  <sup>l</sup> -> <sup>1</sup> (lumped sub-entry marker 'l' is really '1');
	    only a lone 'l' text node whose parent is <sup> is rewritten.
	  <sub>/<u> left as-is (no translation).
	"""
	p = LexborHTMLParser(body, is_fragment=True)   # is_fragment drops <html><head><body>
	root = p.root
	if root is None:
		return None

	def norm_lang(v):
		# SR-CYR -> sr, EN-US -> en, RU -> ru, ...
		return v.strip().lower().split('-')[0]

	# Remove Word track-change comment placeholders (class MsoCommentText, e.g.
	# body is literally `[MS1]`) ENTIRELY - drop the element and its content,
	# not just the class (which phase 3 would otherwise merely unwrap/keep).
	for el in list(root.traverse()):
		cls = el.attributes.get('class')
		if cls and 'MsoCommentText' in cls.split():
			el.replace_with('')

	# 0) One pre-order pass over elements AND text nodes that folds the four
	#    pre-class-rename steps together (previously 4 separate traversals):
	#      - drop structural tags entirely (drop the tag AND its content):
	#        <a> (Word track-change/bookmark links, e.g. <A href=...#_msocom_N>[MS1]);
	#        unwrap (drop the tag, keep text/descendants): <h1> (markers).
	#      - Wingdings '?' -> split into pieces with a '+' per '?' inside a
	#        <sup> (the only Wingdings glyph; font-family stripped in phase 3,
	#        so detect the marker here); Symbol-font glyphs are handled elsewhere;
	#      - <sup>0</sup>/<sup>°</sup> -> drop the tag, keep '°' (degree sign);
	#      - lone <sup>l</sup> -> keep tag, rewrite 'l' to '1' (corrupted marker).
	#    Markers are disjoint and unwrapping a/h1 only reparents, so the order
	#    within this single pass matches the old separate passes.  Run before
	#    phase 1 creates new <sup> from class=style1, so those are untouched.
	for node in list(root.traverse(include_text=True)):
		if node.is_text_node:
			t = node.text()
			if '?' in t:
				par = node.parent
				while par is not None:
					if 'wingdings' in (par.attributes.get('style') or '').lower():
						break
					par = par.parent
				if par is not None:
					pieces = t.split('?')
					for i, piece in enumerate(pieces):
						if piece:
							node.insert_before(piece)
						if i < len(pieces) - 1:
							s = p.create_node('sup')
							s.insert_child('+')
							node.insert_before(s)
					node.replace_with('')
			elif t == 'l' and node.parent is not None and node.parent.tag == 'sup':
				node.replace_with('1')
		elif node.tag == 'h1':
			node.unwrap()
		elif node.tag == 'a':
			node.remove()
		elif node.tag == 'sup' and node.text() in ('0', '\u00b0'):
			node.replace_with('\u00b0')

	# 1) class-based tag rename (style1 -> sup, style2 -> i, style3 -> b).
	#    Rebuild the node (tags are immutable in selectolax); class is dropped,
	#    lang copied through norm_lang; other attrs (incl. style) carried over.
	for sp in list(root.css('span')):
		parts = (sp.attributes.get('class') or '').split()
		if not parts:
			continue
		if 'style3' in parts:
			tag, b = 'b', p.create_node('b')
		elif 'style2' in parts:
			tag, b = 'i', p.create_node('i')
		elif 'style1' in parts:
			tag, b = 'sup', p.create_node('sup')
		else:
			continue
		for k, v in sp.attrs.items():
			if k == 'class':
				continue
			if k == 'lang':
				b.attrs['lang'] = norm_lang(v)
			else:
				b.attrs[k] = v
		# Move ALL direct children in document order (elements as whole subtrees,
		# then interleaved text).  A two-step move (elements first, text second)
		# would reorder: any <sup>/<sub> that appears AFTER running text inside the
		# span would jump to the front.  el.iter(include_text=True) yields
		# direct children in source order.
		for c in list(sp.iter(include_text=True)):
			b.insert_child(c, move=True)
		sp.replace_with(b)
	# 2) RSANU2: translate all child text within RSANU2 spans.
	#    MUST run before phase 3 strips FONT-FAMILY:rsanu2 (else the
	#    RSANU2 style marker vanishes and these nodes go untranslated).
	to_translate = []
	for node in root.traverse(include_text=True):
		if node.is_text_node and node.text():
			par = node.parent
			while par is not None:
				if 'RSANU2' in (par.attributes.get('style') or ''):
					to_translate.append(node)
					break
				par = par.parent
	for node in to_translate:
		node.replace_with(node.text().translate(rsanu2))
	# 2b) SYMBOL: translate all child text within Symbol spans (Symbol-font
	#     glyphs are Latin letters/symbols that render as old-Cyrillic-derived
	#     Greek in the Symbol face; map to regular Greek letters).  Runs before
	#     phase 3 strips FONT-FAMILY:Symbol (else the marker vanishes and the
	#     glyphs go untranslated).  Disjoint from RSANU2 (a span carries one
	#     font-family).
	to_translate = []
	for node in root.traverse(include_text=True):
		if node.is_text_node and node.text():
			par = node.parent
			while par is not None:
				if 'symbol' in (par.attributes.get('style') or '').lower():
					to_translate.append(node)
					break
				par = par.parent
	for node in to_translate:
		text = node.text()
		if entry is not None and entry in SYM_OVERRIDES:
			text = text.translate({**symbol_font, **SYM_OVERRIDES[entry]})
		else:
			text = text.translate(symbol_font)
		node.replace_with(text)
	# 3) normalize lang (lang= and mso-ansi-language -> lang=), strip MsoNormal
	#    class and presentation declarations, drop now-empty style attrs.
	#    Collect mso-bidi-font-style:italic / mso-bidi-font-weight:bold nodes
	#    for the tag-rebuild pass in phase 4.  Stripped font-family values are
	#    rsanu2, Symbol and other alternate/glyph faces (Times New Roman,
	#    TNRa01, Arial Narrow).
	STRIP_PROPS = {
		'margin', 'layout-grid-mode', 'text-align', 'text-indent',
		'mso-bidi-font-size', 'letter-spacing', 'mso-bookmark',
		'mso-prop-change', 'margin-left', 'font-style',
		'mso-bidi-font-style', 'mso-bidi-font-weight', 'font-weight',
		'display', 'mso-hide', 'background', 'color',
	}
	STRIP_FONTS = {'rsanu2', 'symbol', 'times new roman', 'oliveraras', 'tnra01', 'arial narrow', 'wingdings'}
	to_rebuild = []
	for el in list(root.traverse()):
		if 'class' in el.attrs:
			del el.attrs['class']
		lang_val = None
		if 'lang' in el.attributes:
			lang_val = norm_lang(el.attributes['lang'])
			el.attrs['lang'] = lang_val
		style = el.attributes.get('style')
		if not style:
			continue
		kept = []
		has_mso = False
		mso_val = None
		make_i = False
		make_b = False
		for decl in style.split(';'):
			decl = decl.strip()
			if not decl or ':' not in decl:
				continue
			prop, val = decl.split(':', 1)
			prop_p = prop.strip().lower()
			val_l = val.strip().lower()
			if prop_p == 'mso-ansi-language':
				has_mso = True
				mso_val = norm_lang(val)
				continue
			if prop_p in ('font-size', 'margin-right'):
				continue
			if prop_p == 'font-family':
				if val_l in STRIP_FONTS:
					continue
				kept.append(decl)
				continue
			if prop_p == 'mso-bidi-font-style' and val_l == 'italic':
				make_i = True
				continue
			if prop_p == 'mso-bidi-font-weight' and val_l == 'bold':
				make_b = True
				continue
			if prop_p == 'font-weight' and val_l == 'bold':
				make_b = True
				continue
			if prop_p in STRIP_PROPS:
				continue
			kept.append(decl)
		if has_mso and (lang_val is None or 'lang' not in el.attributes):
			lang_val = mso_val
			el.attrs['lang'] = lang_val
		if make_i:
			to_rebuild.append((el, 'i'))
		if make_b:
			to_rebuild.append((el, 'b'))
		if kept:
			el.attrs['style'] = '; '.join(kept)
		else:
			del el.attrs['style']

	# 4) rebuild collected italic/bold nodes to <i>/<b> (tags are immutable in
	#    selectolax; rebuild, dropping class, carrying lang and other attrs).
	for el, tag in to_rebuild:
		if el.tag == tag:
			continue
		b = p.create_node(tag)
		for k, v in el.attrs.items():
			if k == 'class':
				continue
			if k == 'lang':
				b.attrs['lang'] = norm_lang(v)
			else:
				b.attrs[k] = v
		# Move ALL direct children in document order (elements as whole subtrees,
		# then interleaved text) so a <sup>/<sub> inside the italic/bold span
		# keeps its original position instead of jumping to the front.
		for c in list(el.iter(include_text=True)):
			b.insert_child(c, move=True)
		el.replace_with(b)
	return p.html


# ---------------------------------------------------------------------------
# SKR abbreviation citations (index 132).
#
# The citations live in a separate pointer index at header offset 132
# (doc/abbreviations.md): 14606 [xor][int32] slots, alternating record_ptr
# (the citation, a <BODY> record) and word_ptr (the key).  Each of the 7303
# entries spans 10 bytes -- record_ptr at +0 (cp1251), word_ptr at +5 (utf-16-
# le), both XORed with 1 -- read exactly like nks.py / convert.py read other
# indices.
#
# The short key (e.g. "Звезда 4") is what appears inside an entry's parens and
# is wrapped in an <a> during conversion; the value is the full bibliographic
# citation (the citation body's text after its headword, since the headword is
# the key itself -- running transform() is required so the citation's RSANU2 /
# symbol-font spans decode).
# ---------------------------------------------------------------------------

# SKR_INDEX is injected here at conversion time (see build_skr_index / the
# ~/skr.js blob).  Nothing in the committed skr.js contains original data.
SKR_DATA_PLACEHOLDER = "/* __SKR_DATA__ */"

# Every entry carries this so skr.js runs once per rendered entry.
SKR_SCRIPT_TAG = '<script src="~/skr.js"></script>'

# Parenthesised run (no nested parens) -- the citation form lives here.
SKR_PAREN_RE = re.compile(r"\(([^()]+)\)")
# Trailing tags / whitespace left over after stripping a citation body.
_SKR_TAG_RE = re.compile(r"<[^>]+>")
_SKR_WS_RE = re.compile(r"\s+")


def preprocess_skr(key):
    """Strip ONLY the trailing comma(s); keep an internal ", РМС" suffix."""
    s = key.strip()
    while s.endswith(","):
        s = s[:-1].strip()
    return s


def build_skr_index(f):
    """Read index 132 and return {processed_key: full_citation_text}.

    transform() is run on every citation so RSANU2 / symbol-font spans decode.
    The stored text is the citation body with the leading headword </b> span
    removed (the headword is the key already shown by the <a> marker), tag-stripped.
    """
    table = nks.getInd(f, 132, xor=False)          # pointer table base
    skr = {}
    for cnt in range(7303):
        rec_ptr = nks.getInd(f, table + cnt * 10 + 0, xor=True)   # citation (cp1251)
        word_ptr = nks.getInd(f, table + cnt * 10 + 5, xor=True)  # key (utf-16-le)
        _, key = nks.getStr(f, word_ptr, xor=True, encoding="utf-16-le", require_body=False)
        _, cit = nks.getStr(f, rec_ptr, xor=True, encoding="cp1251", require_body=False)
        if key is None or cit is None:
            continue
        k = preprocess_skr(key)
        if not k:
            continue
        cit_html = transform(cit, entry=None) or ""
        i = cit_html.find("</b>")         # headword close = the key itself
        if i != -1:
            cit_html = cit_html[i + 4:]
        # strip tags, decode entities (citations carry &nbsp;), collapse space
        text = _SKR_TAG_RE.sub(" ", cit_html)
        text = html.unescape(text)
        text = _SKR_WS_RE.sub(" ", text).strip()
        if text and k not in skr:         # first occurrence wins
            skr[k] = text
    return skr


# Cyrillic span covering both cases plus ј (U+0410–U+04FF).
_SKR_CYRILLIC = r"\u0400-\u04FF"


def build_skr_scan_pattern(keys):
    """Compile the regex that finds every SKR key occurrence in a string.

    Keys are tried longest-first (so e.g. \А\u043d\u0442. 1  is not matched
    inside \А\u043d\u0442. 10) and each match is bounded by a non-alphanumeric,
    non-Cyrillic character (\u0400-\u04FF) on both sides.  Matching the key as a
    bounded substring -- rather than splitting the paren on separators -- means
    multiple references separated by either \",\" or \и \с ("and") are
    handled uniformly, and keys carrying an internal \", РМС\" are still found
    as one contiguous token instead of being torn apart by a comma split.
    """
    altern = "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True))
    return re.compile(
        r"(?<![0-9A-Za-z" + _SKR_CYRILLIC + r"])(" + altern
        + r")(?![0-9A-Za-z" + _SKR_CYRILLIC + r"])"
    )


def wrap_skr(html, keyset, scan_pat=None):
    """Wrap every SKR key found inside each paren with <a>key</a>.

    A single bounded-substring scan over each paren finds all key occurrences
    regardless of the separator between them (",", \и \с, spacing).  The scan
    keys are the exact keys plus the РМС-stripped stems of the ", РМС" keys
    (see main()), so a bare stem such as "Војн. И." (whose only index entry is
    "Војн. И., РМС") is wrapped too.  The <a> carries no attributes so skr.js
    matches purely by text content against the injected index; skr.js applies
    the same ", РМС" fallback when resolving the <a> text.  Surrounding text
    and whitespace are left untouched.
    """
    if not keyset:
        return html
    if scan_pat is None:
        scan_pat = build_skr_scan_pattern(keyset)

    def repl(m):
        return scan_pat.sub(lambda mm: "<a>" + mm.group(1) + "</a>", m.group(0))

    return SKR_PAREN_RE.sub(repl, html)


def add_skr_index_to_slob(w, skr):
    """Inject the SKR index into the pre-written skr.js and add it as ~/skr.js.

    The committed skr.js carries the SKR_DATA_PLACEHOLDER token; replace it with
    the JSON object literal built from index 132.  The data is only baked
    into the slob here -- never committed.
    """
    script = open(os.path.join(os.path.dirname(__file__), "skr.js"),
                  encoding="utf-8").read()
    script = script.replace(SKR_DATA_PLACEHOLDER, json.dumps(skr, ensure_ascii=False))
    w.add(script.encode("utf-8"), "~/skr.js", content_type=slob.MIME_JS)


def main():
	"""Run the full document-to-slob conversion.

	Writes the slob to a temp file first and atomically renames it over the
	outfile, so a crash mid-scan never leaves a half-written (or missing)
	outfile in place.
	"""
	parser = argparse.ArgumentParser(
		description="Convert the Srpski elektronski rečnik document to a .slob."
	)
	parser.add_argument(
		"-i", "--infile", default="Docum.nks",
		help="input Docum.nks path (default: Docum.nks)"
	)
	parser.add_argument(
		"-o", "--outfile", default="srpski.slob",
		help="output .slob path (default: srpski.slob)"
	)
	parser.add_argument(
		"-f", "--force", action="store_true",
		help="overwrite an existing outfile without prompting (default: ask first)"
	)
	args = parser.parse_args()

	if os.path.exists(args.outfile) and not args.force:
		answer = input(
			"{} already exists. Overwrite? [y/N] ".format(args.outfile)
		).strip().lower()
		if answer not in ("y", "yes"):
			print("Aborted: left existing file untouched.")
			return

	# Write to a temp file in the same dir, then rename over the outfile so the
	# overwrite is atomic (a crash mid-scan can't leave a corrupt/partial file).
	tmpfile = "{}.{}.tmp".format(args.outfile, os.getpid())
	if os.path.exists(tmpfile):
		os.remove(tmpfile)

	nksFile = open(args.infile, "rb")
	try:
		begin = nks.getInd(nksFile, IND)          # raw header int (offset 108, xor=False)
		end   = nks.getInd(nksFile, IND + 4)      # raw header int (offset 112)
		count = (end - begin) // STRIDE

		w = slob.create(tmpfile)
		w.tag("label", "Српски електронски речник")

		# Read the SKR abbreviation-citation index ONCE (before the dictionary
		# entries) and bake it into the ~/skr.js blob.
		skr = build_skr_index(nksFile)
		# Display forms: the exact keys plus the РМС-stripped stems of keys that
		# carry the ", РМС" suffix (not handled in the original program!)
		# Only stems with NO bare-key variant need adding; others already match.
		display_keys = list(skr)
		for k in skr:
			if k.endswith(", РМС"):
				stem = k.rsplit(", РМС", 1)[0]
				if stem not in skr:
					display_keys.append(stem)
		# Precompile the key-occurrence scan once; reuse for every entry.
		skr_pat = build_skr_scan_pattern(list(dict.fromkeys(display_keys)))
		add_skr_index_to_slob(w, skr)   # inject index into skr.js, add as blob

		with tqdm(total=count, unit_scale=True, unit="entries", disable=None) as pbar:
			for i in range(count):
				slot = begin + i * STRIDE
				word_ptr   = nks.getInd(nksFile, slot, xor=True)
				record_ptr = nks.getInd(nksFile, slot + 5, xor=True)
				length, body = nks.getStr(nksFile, record_ptr)  # cp1251, must be <BODY>
				length, headword = nks.getStr(nksFile, word_ptr,
											encoding='utf-16-le',
											require_body=False)  # UTF-16 headword
				if body is None or headword is None:
					continue
				headword = headword.replace('\u006c', '')  # drop stray Latin 'l' from headword
				try:
					html = transform(body, entry=i + 1)  # entry number for per-entry Symbol overrides
				except Exception as e:
					print(i, headword, ":", type(e).__name__, e)
					continue
				if html is None:
					continue
				# Wrap matched SKR keys in <a> markers, then load skr.js for the entry.
				html = wrap_skr(html, skr.keys(), skr_pat)
				html = SKR_SCRIPT_TAG + html
				w.add(html.encode("utf-8"), headword, content_type=slob.MIME_HTML)
				pbar.update(1)

		w.finalize()
	except BaseException:
		# clean up the temp file so we never leave a stray one behind
		if os.path.exists(tmpfile):
			os.remove(tmpfile)
		raise
	else:
		os.rename(tmpfile, args.outfile)
	finally:
		nksFile.close()


if __name__ == "__main__":
	main()
