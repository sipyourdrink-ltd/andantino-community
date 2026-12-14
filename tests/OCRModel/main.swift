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

// A warning can affect a skipped PDF, a searchable PDF, or both in one scan.
let ocrCases: [(json: String, issues: [LibraryReadiness.OCRIssue], canSearch: Bool)] = [
    (#"{"ready":1,"skipped":[],"scope_notes":["ocr-languages-unavailable"]}"#, [.languages], true),
    (#"{"ready":0,"skipped":[{"reason":"ocr-helper-unavailable","count":1}]}"#, [.helper], false),
    (#"{"ready":1,"skipped":[{"reason":"ocr-languages-unavailable","count":1}],"scope_notes":["partial-ocr","ocr-languages-unavailable","ocr-helper-unavailable"]}"#, [.helper, .languages], true),
    (#"{"ready":1501,"skipped":[],"scope_notes":["scope-too-large","ocr-helper-unavailable"]}"#, [.helper], false),
    (#"{"ready":0,"skipped":[{"reason":"no-text-layer","count":1}],"scope_notes":["no-readable-text"]}"#, [], false)
]
for item in ocrCases {
    let state = try d.decode(LibraryReadiness.self, from: Data(item.json.utf8))
    precondition(state.ocrIssues == item.issues && state.permitsSearch == item.canSearch, item.json)
}
print("PASS OCR warnings for skipped and searchable PDFs, and genuine blank pages")

// Folder switches and scans invalidate the result list. A successful retry
// clears only the matching path, and dismissing advice keeps any engine error.
var errors = SearchErrors()
errors.missingSourcePath = hit.path
precondition(errors.message != nil)
errors.clearMissingSource(ifMatching: "/tmp/other.pdf")
precondition(errors.message != nil)
errors.clearMissingSource(ifMatching: hit.path)
precondition(errors.message == nil)
errors.engine = "Indexing failed"
errors.missingSourcePath = hit.path
precondition(errors.message != nil && errors.message != errors.engine)
errors.clearMissingSource()
precondition(errors.message == "Indexing failed")
errors.missingSourcePath = hit.path
errors.dismiss()
precondition(errors.message == "Indexing failed")
errors.dismiss()
precondition(errors.message == nil)
print("PASS missing-source recovery, result invalidation and error dismissal")
