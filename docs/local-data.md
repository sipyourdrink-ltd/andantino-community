# Which folder can I search?

Open **Can I search?** to see how many files in the selected folder are ready. The Mac app remembers multiple folders. **Only the folder from the last completed scan is searchable.** The menu bar count can include earlier folders and missing files.

Choose a folder containing only files you want indexed. Scans can include hidden files and files in subfolders.

If you use an [AI client](mcp.md#configure-a-stdio-client), **disconnect it before switching folders, removing one or rescanning**. The MCP bridge uses the saved scan independently of the folder list. Confirm the approved folder in `library-readiness.json` before reconnecting. The client may forward file paths, headings and excerpts to its provider.

## Refresh the results

| English | Русский | עברית |
| --- | --- | --- |
| Search Folder | Папка для поиска | תיקייה לחיפוש |
| Can I search? | Можно ли искать? | אפשר לחפש? |
| Rescan Folder | Проверить папку заново | סריקה חוזרת של התיקייה |
| Search This Folder | Искать в этой папке | חיפוש בתיקייה הזו |

1. To return to folder A after scanning B, select A under **Search Folder**. Selecting a saved folder does not rescan it.
2. Choose **Can I search?** → **Rescan Folder**. Rescan after file changes too. Missing files drop out of results after a successful rescan, though their indexed text can remain on disk.
3. When ready, choose **Search This Folder** and search again. If a file moved elsewhere, select or add its new folder.

If nothing is ready, check **Skip reasons** when available and the [tested formats](install.md#what-can-i-search). If the folder is too large, try a smaller subfolder.

For [scanned PDFs](ocr-build.md#how-this-preview-handles-scans), use **Preview Source** to check the original page. Recognition of printed English, Russian and Hebrew can miss words.

## What stays on your Mac

Removing a folder from **Folders…** leaves your originals and indexed data in place. Moving `Andantino.app` to the Trash also leaves these local records behind.

- `~/Library/Application Support/Andantino/kb/` holds file paths, extracted text including OCR, the search index and the last completed scan details.
- `~/Library/Application Support/Andantino/logs/engine.log` contains engine diagnostics. Review it before sharing.
- `~/.cache/kb/translate.json` can store the language pair, search text with normalized spacing and its translation in plain text. This cache is shared across folders.

By default, the app may also search in English when it treats a Cyrillic query as Russian. New translations run on this Mac and require macOS 26 or later with the language pair installed. Search works without translation.

The MCP bridge disables translation. The app has no translation switch in Settings. Starting the engine with `KB_XLANG=0` disables translation without clearing the cache.

## Check a language result

Use this **0.2.1 Preview** table to identify the step you are checking. **Unverified** means there is no reviewed result for that step. The interface language is independent of the query. **No catalog** refers to the interface resources in this build. **No default pair** refers to optional query translation.

| Query | Text PDF | Scanned page (OCR) | Interface | Optional translation | Source preview |
| --- | --- | --- | --- | --- | --- |
| Simplified Chinese (zh-Hans) | Unverified | Unverified | No catalog | No default pair | Unverified |
| Traditional Chinese (zh-Hant-TW) | Unverified | Unverified | No catalog | No default pair | Unverified |
| Hindi (Devanagari) | Unverified | Unverified | No catalog | No default pair | Unverified |
| Mixed script with a Latin code | Unverified | Unverified | Independent | Unverified | Unverified |

1. Try a distinctive phrase copied from the original page. For a mixed query, try the Latin code alone, then add the surrounding words. Check which words actually appear on the page.
2. Choose **Preview Source**. Compare the filename, page number and surrounding sentence with the PDF. A short quote or one repeated on several pages can leave the page unknown. Use **Previous Page** or **Next Page** to check manually. For a scan, compare the recognized words with the image.
3. If **Can I search?** shows **Limited language support for text recognition**, some scans may be incomplete. Choose **Rescan Folder**. If the warning persists, check the original image or try a copy with selectable text. Keep the original.
4. If the optional translation pair is unavailable, search in the document’s own words. The default extra query is Russian to English. An absent translation does not tell you whether the scan was readable.

[Try the fictional examples and record the result](language-review.md#check-the-page).
