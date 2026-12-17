# Try offline OCR on five fictional PDFs

[Save the five PDFs together](https://github.com/sipyourdrink-ltd/andantino-community/tree/v0.2.1/docs/scans) in a new folder. Keep this README and the separate text examples outside it. In Andantino, add the folder and wait for indexing. Four files should be searchable. The blank page has no text to index.

| Search | Expected source | What to check |
| --- | --- | --- |
| `Малиновый` | [scan-ru.pdf](scan-ru.pdf), page 1 | Малиновый сад · 58271 |
| `Nectarine` | [scan-en.pdf](scan-en.pdf), page 1 | Nectarine orchard · 84962 |
| `התפוזים` | [scan-he.pdf](scan-he.pdf), page 1 | גינת התפוזים · 32619 |
| `Orchid` | [mixed.pdf](mixed.pdf), page 1 | Selectable text · 72941 |
| `Blueberry` | [mixed.pdf](mixed.pdf), page 2 | English scan · 75619 |
| `фестиваль` | [mixed.pdf](mixed.pdf), page 3 | Russian scan · 48537 |
| `הילדים` | [mixed.pdf](mixed.pdf), page 4 | Hebrew scan · 69315 |

Use **Preview Source** to compare a result with the original page. The recognized text can be wrong. In the 0.2.0 Preview test, the offline engine and the [read-only MCP bridge](../mcp.md) each returned all seven expected sources first. The bridge returned an `ocr_page` value for each scanned result and omitted it for the selectable cover. [blank.pdf](blank.pdf) was skipped.

## File checksums

```text
7c39ca98339b5973e5922d2234ef14275c9cf70eab961bd51c81a80afa4b809b  blank.pdf
20818971a7f788e6be451535289845488eb32cf63ff585bf97c4e1cff52a9f77  mixed.pdf
1436f992077a84a186542552dd4ad6501cb3a145beb8dd1d53de9829c8e1351b  scan-en.pdf
89901abc66894c10f7f4b35a63b6109e4d3aaabad7d81f49e1e6b3ca2e7dbf45  scan-he.pdf
fb857aa0aa09d1dd7e4017cc23a2faba2771cf75ade5497fb00d92f620ef7206  scan-ru.pdf
```
