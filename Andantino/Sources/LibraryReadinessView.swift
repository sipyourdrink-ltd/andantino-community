import SwiftUI

struct LibraryReadinessView: View {
    @Environment(\.dismiss) private var dismiss
    let folder: URL?
    let snapshot: LibraryReadiness?
    let sourceCheck: SourceCheck?
    let indexing: Bool
    let online: Bool
    let chooseFolder: () -> Void
    let rescan: () -> Void
    let returnToSearch: () -> Void

    private var current: LibraryReadiness? {
        guard let folder, let path = snapshot?.folder,
              SearchViewModel.canonicalFolder(URL(filePath: path)) == folder else { return nil }
        return snapshot
    }

    private var failed: Bool {
        current?.scopeNotes?.contains("scan-failed") == true
    }

    private var canSearch: Bool {
        online && !indexing && current?.permitsSearch == true
    }

    private var hasUnreadableScans: Bool {
        current?.skipped.contains { $0.reason == "no-text-layer" && $0.count > 0 } == true
            || current?.scopeNotes?.contains("partial-ocr") == true
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Can I search?")
                        .font(.title2.weight(.semibold))
                        .accessibilityAddTraits(.isHeader)
                    Spacer()
                    Button("Dismiss") { dismiss() }
                        .keyboardShortcut(.cancelAction)
                }
                verdict.font(.headline)
                if let folder {
                    Text("Selected folder: \(folder.lastPathComponent)")
                        .textSelection(.enabled)
                }
            }

            if folder != nil {
                Divider()
                Grid(alignment: .leading, horizontalSpacing: 20, verticalSpacing: 10) {
                    if current?.scopeTooLarge != true {
                        metric("Ready to search", value: readyCount)
                    }
                    metric("Changes since the previous scan",
                           value: changeCount)
                    metric("Files skipped",
                           value: skippedCount)
                    metric("Last explicit source check",
                           value: sourceStatus)
                }
                if let skips = current?.skipped, !skips.isEmpty {
                    DisclosureGroup("Skip reasons") {
                        ForEach(skips) { skip in
                            LabeledContent(reason(skip.reason)) {
                                Text(skip.count, format: .number)
                            }
                            .accessibilityElement(children: .combine)
                        }
                    }
                }
                footer
            }

            Divider()

            HStack {
                if folder == nil || (!indexing && current?.scopeTooLarge == true) {
                    Button("Choose Folder", action: chooseFolder)
                        .buttonStyle(.borderedProminent)
                } else if indexing {
                    ProgressView().controlSize(.small)
                    Text("Wait for this scan to finish.")
                } else if hasUnreadableScans || !canSearch {
                    Button("Rescan Folder", action: rescan)
                        .buttonStyle(.borderedProminent)
                        .disabled(!online)
                    if canSearch {
                        Button("Search This Folder", action: returnToSearch)
                    }
                } else {
                    Button("Search This Folder", action: returnToSearch)
                        .buttonStyle(.borderedProminent)
                    Button("Rescan Folder", action: rescan)
                }
                Spacer(minLength: 0)
            }
        }
        .padding(22)
        .frame(minWidth: 420, idealWidth: 500)
    }

    @ViewBuilder private var verdict: some View {
        if folder == nil { Text("Choose a folder to begin.") }
        else if indexing { Text("Indexing is in progress") }
        else if current?.scopeTooLarge == true {
            Text("The index is not ready for a folder this large. Choose a smaller subfolder.").fixedSize(horizontal: false, vertical: true)
        }
        else if !online { Text("Search is temporarily unavailable") }
        else if failed { Text("The folder needs attention") }
        else if canSearch { Text("Ready to search") }
        else if current?.needsRescan == true {
            Text("Search uses the latest completed scan. Rescan this folder to search it.")
                .fixedSize(horizontal: false, vertical: true)
        }
        else if current?.ready == nil { Text("Search is temporarily unavailable") }
        else { Text("No searchable files yet") }
    }

    private var readyCount: Text {
        guard let ready = current?.ready, let total = current?.total else { return Text("Unknown") }
        return Text("\(ready) of \(total)")
    }

    private var changeCount: Text {
        guard let added = current?.newCount, let changed = current?.changed else { return Text("Unknown") }
        return Text("\(added) new, \(changed) changed")
    }

    private var skippedCount: Text {
        guard let current, current.total != nil else { return Text("Unknown") }
        return Text(current.skipped.reduce(0) { $0 + $1.count }, format: .number)
    }

    private var sourceStatus: Text {
        guard let sourceCheck else { return Text("Not checked") }
        switch sourceCheck.outcome {
        case .pageVerified(let page): return Text("Page \(page) verified")
        case .openedWithoutPage: return Text("Source opened, page unverified")
        case .unavailable: return Text("Source unavailable")
        }
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 5) {
            if let date = current?.checkedDate {
                Text("Last completed scan: \(date.formatted(date: .abbreviated, time: .shortened))")
            } else {
                Text("Scan time is unknown.")
            }
            if let sourceCheck {
                Text("Source check: \(sourceCheck.checkedAt.formatted(date: .abbreviated, time: .shortened))")
            }
            Text("Counts cover supported files in this folder and its subfolders.")
            let issues = current?.ocrIssues ?? []
            if !issues.isEmpty {
                ForEach(issues, id: \.self) { issue in
                    Text(reason(issue.rawValue)).fontWeight(.medium)
                }
                if current?.scopeTooLarge != true {
                    Text("Search may miss scanned text. Rescan the folder. If the problem persists, reinstall Andantino and rescan.")
                }
            } else if hasUnreadableScans {
                Text("Some PDF pages were blank or unreadable. Check the scans if text is missing.")
            }
        }
        .font(.callout)
        .fixedSize(horizontal: false, vertical: true)
    }

    private func metric(_ label: LocalizedStringKey, value: Text) -> some View {
        GridRow {
            Text(label).fixedSize(horizontal: false, vertical: true)
            value.fontWeight(.medium).monospacedDigit()
        }
        .accessibilityElement(children: .combine)
    }

    private func reason(_ code: String) -> LocalizedStringKey {
        switch code {
        case LibraryReadiness.OCRIssue.helper.rawValue: "Text recognition helper unavailable"
        case LibraryReadiness.OCRIssue.languages.rawValue: "Limited language support for text recognition"
        case "no-text-layer": "No readable text"
        case "duplicate": "Duplicate"
        case "access", "unreadable": "Could not read file"
        case "unsupported": "Unsupported file"
        default: "Other extraction or indexing issue"
        }
    }
}
