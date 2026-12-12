<!---->
/* skr.js
 * Interactive citation (SKR) expansion for the srpski.nks slob.
 *
 * Usage: include exactly once, near the start of every entry:
 *   <script src="~/skr.js"></script>
 *
 * During conversion (convert.py::main) the following substitutions happen:
 *   1. The __SKR_DATA__ placeholder is replaced by the full
 *      key->citation-text index built from index 132
 *      (the compact JSON is injected ONCE into this file).
 *   2. Every SKR citation key found inside an entry's source text is
 *      wrapped in <a>...</a> by the converter (see convert.py::wrap_skr).
 *
 * At run time, clicking a citation key toggles its expansion: the short
 * key is replaced by the full bibliographic citation; a second click
 * collapses it back to the original key. No <a> element is touched more
 * than once (tracked via a WeakMap).
 *
 * The file is pre-written verbatim in the repository; only the data
 * block changes per build. No styling, no tooltips.
 */
(function () {
	'use strict';

	var SKR_INDEX = /* __SKR_DATA__ */;

	// This guard lives inside the IIFE above so that a bare `return` is legal
	// JS. With no injected index there is nothing to expand, so log an error
	// and stop; the script otherwise relies on SKR_INDEX being a real object.
	if (typeof SKR_INDEX !== 'object' || SKR_INDEX === null ||
	    typeof SKR_INDEX.hasOwnProperty !== 'function') {
		console.error('skr.js: SKR_INDEX missing or empty; citation expansion disabled.');
		return;
	}

	document.addEventListener('DOMContentLoaded', function() {

		// key text -> element that was created for that key
		var KEY_OF = new WeakMap();

		function resolve(key) {
			if (Object.prototype.hasOwnProperty.call(SKR_INDEX, key)) {
				return SKR_INDEX[key];
			}
			var rms = key + ", РМС";
			if (Object.prototype.hasOwnProperty.call(SKR_INDEX, rms)) {
				return SKR_INDEX[rms];
			}
			return null;
		}

		function toggleCitation(anchor) {
			if (KEY_OF.has(anchor)) {
				// already expanded -> collapse back to the original key
				anchor.textContent = KEY_OF.get(anchor);
				KEY_OF.delete(anchor);
			} else {
				// not expanded yet -> expand only if key resolves to a citation
				var key = anchor.textContent;
				var cit = resolve(key);
				if (cit) {
					anchor.textContent = cit;
					KEY_OF.set(anchor, key);
				}
			}
		}

		var anchors = document.querySelectorAll('a');
		for (var i = 0; i < anchors.length; i++) {
			(function(anchor) {
				anchor.addEventListener('click', function(evt) {
					evt.preventDefault();
					toggleCitation(anchor);
				});
			})(anchors[i]);
		}

	});

	// prettier: /* __SKR_ENTRIES__ */
})();
