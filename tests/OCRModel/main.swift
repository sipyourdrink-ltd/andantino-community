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
