# Review search languages in Andantino Preview

Use a separate test library with fictional documents. Record the app version, build, macOS version, interface language and input method. Keep personal paths and document contents out of screenshots. The [installation warnings](install.md) still apply.

## Check the page

1. Put only [Bulletin.pdf](examples/Bulletin.pdf) and [Short.pdf](examples/Short.pdf) in a new, empty folder. Check the [sample hashes](examples/README.md). Follow the [folder precautions](local-data.md) before changing libraries.
2. From an empty library choose **Add Folder…**. With an existing library use **Folders…** → **Add Folder**. Confirm the active folder under **Can I search?** and wait for both files. Choose **Search This Folder** when available.
3. Search for each word below. Choose **Preview Source** and compare the filename, page and sentence. Record finding a result and opening the right page separately.

| Query | Expected document | Page | Sentence to compare |
| --- | --- | --- | --- |
| `Nectarine` | Bulletin.pdf | 2 | The Nectarine survey will begin at sunrise on Thursday at the western lake. |
| `Saffron` | Short.pdf | 1 | Saffron bulletin. Meet at noon. |

The Juniper sentence on page 1 of Bulletin.pdf is a look-alike. If the app offers manual browsing, record **page unverified** and check the page yourself. For an OCR comparison, use the [separate scan examples](scans/README.md) in their own folder. Keep the text and scan trials separate because both contain Nectarine.

**Scope of the local check.** In the 0.2.1 source build (build 9), PDFKit found each word on the expected page. The app’s `PDFSourcePageMatch.page` located each full sentence. It returned no page for either single word or for the repeated fragment `survey will begin`. This checks page lookup with supplied quotes. The app’s index, ranking and interactive preview still need a full run.

## Review the interface

The inventory below comes from the 0.2.1 source build. The checks in the right column are pending manual review. Use English, Russian and Hebrew first, including right-to-left layout.

| Surface | Source observation | Check in the app |
| --- | --- | --- |
| [Localizable.xcstrings](../Andantino/Resources/Localizable.xcstrings) | English is the source language. All 128 entries have Russian and Hebrew values. There are no Chinese or Hindi entries. | Check meaning and shortened labels with a fluent reviewer. Keep **Rescan Folder** distinct from **Search This Folder**. |
| [SearchView.swift](../Andantino/Sources/SearchView.swift) | All 46 distinct keys extracted from this view exist in the catalog. `Text(message)` and `Text(verdict)` display runtime strings. The fallback verdict can arrive in Russian when confidence is absent. | Check an error, a weak result and the fallback in each interface language. Record any unexpected language. Preserve literal filenames and queries. |
| [SearchNotice.swift](../Andantino/Sources/SearchNotice.swift) and [its caller](../Andantino/Sources/SearchView.swift) | The keyboard-layout action searches the original text. A near-word suggestion uses the same **Search for** label with a different query. It can appear with a missing-word or translation notice, or when there are no results. | Test both actions separately. For a layout correction, check that the typed query returns. For a near-word suggestion, check that the offered query runs. Try a long mixed-script query. Check the middle truncation, spoken label and full submitted text. |
| Status bar | `%lld docs` uses one format per language without plural variants. Engine status and the folder name each have a one-line limit. | Check plural forms at 0, 1, 2, 5 and 21. Try a long fictional folder name at the narrowest width. Check truncation, larger text and room for the count and actions. |
| [SourcePDFView.swift](../Andantino/Sources/SourcePDFView.swift) | The extracted `Done` key is absent from the app catalog. | Check the actual button label in each language before requesting a translation. |
| VoiceOver | Search and notice icons are hidden from accessibility. The clear button has the label **Clear search**. | Tab through the field, clear button, notice action, results and page controls. Check that the message and action are read once in order, the page is announced and focus returns after dismissal. |

## Record separate outcomes

For each trial record the fictional file, query, script, expected page, actual words, observed page and any missing language data. Distinguish text extraction, OCR, retrieval, optional query translation and source preview. Record an unavailable step as **unverified**. Record a completed check that missed its target as **failed**.

Keep the [installation](install.md#which-languages-can-i-search) and [local data](local-data.md#check-a-language-result) tables aligned. Require a reproducible example and tested build for each positive claim. Wait for the independent Chinese and Hindi search runs before changing those cells. Review interface translations separately.
