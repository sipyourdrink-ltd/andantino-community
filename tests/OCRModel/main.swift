import PDFKit
import Foundation
let entry = #"{"path":"/tmp/example.pdf","score":1,"text":"A meaningful fragment","start_line":4}"#
let d = JSONDecoder()
let hit = try d.decode(SearchHit.self, from: Data(entry.utf8))
precondition(hit.ocrPage == nil && hit.startLine == 4)
let encoded = String(entry.dropLast()) + #","ocr_page":2}"#
let scanned = try d.decode(SearchHit.self, from: Data(encoded.utf8))
precondition(scanned.ocrPage == 2)
let encodedAgain = try JSONEncoder().encode(scanned)
precondition(String(decoding: encodedAgain, as: UTF8.self).contains("\"ocr_page\":2"))
func index(_ value:Int?, count:Int) -> Int? {
 SourceSelection(url: scanned.fileURL, quote: nil, folder: scanned.fileURL.deletingLastPathComponent(), ocrPage:value).scanIndex(pageCount:count)
}
for x in [Int.min,-1,0,3,Int.max] { precondition(index(x,count:2) == nil) }
precondition(index(nil,count:2) == nil)
precondition(index(1,count:2) == 0)
precondition(index(2,count:2) == 1)
precondition(index(2,count:1) == nil)
precondition(index(2,count:0) == nil)
print("PASS native and OCR hit decode + roundtrip, 10 valid, invalid or stale OCR page hints")

// A scan of B replaces the scope for A, even if A was scanned before. An
// incomplete scan can also have a timestamp from the last successful scan.
let readinessCases: [(json: String, needsRescan: Bool, canSearch: Bool)] = [
    (#"{"folder":"/tmp/A","ready":null,"skipped":[],"scope_notes":["never-scanned"]}"#, true, false),
    (#"{"checked_at":"2026-10-10T12:00:00Z","skipped":[],"scope_notes":["scan-incomplete"]}"#, true, false),
    (#"{"ready":1,"skipped":[],"scope_notes":["last-completed-scan","no-prior-scan"]}"#, false, true),
    (#"{"ready":0,"skipped":[],"scope_notes":["no-eligible-files"]}"#, false, false),
    (#"{"skipped":[],"scope_notes":["scan-in-progress"]}"#, false, false),
    (#"{"skipped":[],"scope_notes":["scan-failed"]}"#, false, false),
    (#"{"ready":1501,"skipped":[],"scope_notes":["scope-too-large"]}"#, false, false)
]
for item in readinessCases {
    let state = try JSONDecoder().decode(LibraryReadiness.self, from: Data(item.json.utf8))
    precondition(state.needsRescan == item.needsRescan, item.json)
    precondition(state.permitsSearch == item.canSearch, item.json)
}
print("PASS search and rescan guidance for \(readinessCases.count) folder states")
