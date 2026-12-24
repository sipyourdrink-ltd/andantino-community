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

If you run the engine from source with Ollama, a passage can fail to get an embedding. Then:

- A new or changed file is left out whole, also from word search, until a rescan succeeds. A changed file's old text is already gone by then. The app counts it under **Other extraction or indexing issue**; the command-line run prints how many passages failed and lists up to 20 of the files.
- A book that was already indexed and is now read [in full](#long-books) keeps its first part and still counts as ready. The rest is tried again on the next rescan.
- The run stops early only when Ollama also fails on a short test text eight times in a row. If it fails now and then, the run finishes without the affected files.
- An index built by an earlier version can hold such passages with a vector of zeros. They stay until the file changes.

To repair such files, rescan the folder that holds them. Then set `KB` to the index folder, write the absolute paths to `list.txt`, one per line, and run:

```sh
python3 engine/kb_index.py --kb-root "$KB" --manifest "$KB/harvest/manifest.ordered.jsonl" \
  --labels "$KB/harvest/manifest.jsonl" --only-paths list.txt
```

The command reaches only the last scanned folder. Check that it prints `0 not found`. Do not use `--rebuild` for this: it starts an empty index, and every other folder must be scanned again.

For [scanned PDFs](ocr-build.md#how-this-preview-handles-scans), use **Preview Source** to check the original page. Recognition of printed English, Russian and Hebrew can miss words.

## Long books

By default only the start of a long book is searchable:

| File | What is indexed |
| --- | --- |
| PDF with more than 60 pages, over 12 MB or made by a publisher or LaTeX tool | usually pages 1–2 |
| PDF from an office tool, up to 120 pages | all pages |
| PDF over 80 MB | nothing |
| EPUB up to 4 MB | the first 60,000 characters |
| EPUB over 4 MB | nothing |

EPUB needs Pandoc.

The source can index long PDF and EPUB books in full. The option is off by default, is stored per folder and is not in the 0.2.1 download. The app has no switch for it.

> **Full-book indexing stores a copy of the text on this Mac. Some licences limit copying. Check yours before you turn it on. Disconnect AI clients if excerpts must not leave.** A connected [AI client](mcp.md) can ask for up to 20 excerpts of 1,600 characters per query, has no total limit and may forward them to its provider.

To turn it on from the command line, quit the app, set `KB` to the index folder and run:

```sh
python3 engine/kb_harvest.py --kb-root "$KB" --phase walk --root /path/to/books --full-books on
for phase in extract dedup classify order; do
  python3 engine/kb_harvest.py --kb-root "$KB" --phase "$phase"
done
python3 engine/kb_index.py --kb-root "$KB" --manifest "$KB/harvest/manifest.ordered.jsonl" \
  --labels "$KB/harvest/manifest.jsonl" --relabel --skipped "$KB/harvest/skipped.jsonl"
```

Over the [local HTTP API](local-api.md), send `POST /api/index` with `{"folder": "/path/to/books", "full_books": true}`. Later runs that leave out the choice keep it.

To turn it off, run the same steps with `--full-books off`, or send `false`. That run removes the added text and its cached copy. Name the same folder: a book stays in full while any folder that contains it has the option on.

What the option changes:

- EPUB files up to 100 MB are accepted (500 MB unpacked). A PDF over 80 MB is still skipped.
- One book adds at most 5,000 passages. Indexing takes longer and the index grows.
- Passages from the added text take at most half of the results while other documents answer. The translated query does not search them.
- Text recognition of scans is unchanged: in a PDF read for pages 1–2 today, later scanned pages are not recognized. Logs, FB2 and MOBI files keep the old limits.

A folder with more than 1,500 searchable files still cannot be searched on its own.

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
