// kb_translate.swift -- on-device query translation for the knowledge-base search.
//
//   kbtr <src> <dst>        e.g. `kbtr ru en`; one line in on stdin, one line out
//
// Uses Apple's Translation framework with an *installed* language pair only:
// the model runs on this Mac, nothing is sent anywhere. If the pair is not
// installed the session throws and the helper exits 2; the caller (kb_translate.py)
// treats that as "no translation" and the search runs exactly as before.
//
// Compiled lazily by kb_translate.py into ~/.cache/kb/ (swiftc -parse-as-library).
import Foundation
import Translation

@main struct KBTranslate {
  static func main() async {
    let args = CommandLine.arguments
    guard args.count == 3 else {
      FileHandle.standardError.write("usage: kbtr <src> <dst>\n".data(using: .utf8)!)
      exit(64)
    }
    let src = Locale.Language(identifier: args[1])
    let dst = Locale.Language(identifier: args[2])
    let status = await LanguageAvailability().status(from: src, to: dst)
    guard status == .installed else {
      FileHandle.standardError.write("pair not installed: \(status)\n".data(using: .utf8)!)
      exit(2)
    }
    do {
      let session = TranslationSession(installedSource: src, target: dst)
      while let line = readLine() {
        let r = try await session.translate(line)
        print(r.targetText.replacingOccurrences(of: "\n", with: " "))
      }
    } catch {
      FileHandle.standardError.write("translate failed: \(error)\n".data(using: .utf8)!)
      exit(2)
    }
  }
}
