import SwiftUI
import UniformTypeIdentifiers

struct FolderPicker: View {
    let folders: [URL]
    let onAdd: ([URL]) -> Void
    let onRemove: (URL) -> Void
    @State private var showPicker = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Saved Folders")
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                Button {
                    showPicker = true
                } label: {
                    Label("Add Folder", systemImage: "plus")
                }
            }

            if folders.isEmpty {
                Text("No folders added yet.")
                    .foregroundStyle(.secondary)
                    .font(.callout)
            } else {
                Text("Removing a folder from this list keeps its files and indexed data.")
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                ForEach(folders, id: \.absoluteString) { folder in
                    HStack {
                        Image(systemName: "folder.fill")
                            .foregroundStyle(.secondary)
                            .accessibilityHidden(true)
                        Text(folder.path(percentEncoded: false))
                            .font(.callout)
                            .lineLimit(1)
                            .truncationMode(.head)
                        Spacer()
                        let removeLabel = String(localized: "Remove \(folder.path(percentEncoded: false)) from the list")
                        Button(role: .destructive) {
                            onRemove(folder)
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(Text(removeLabel))
                        .help(removeLabel)
                    }
                    .padding(.vertical, 2)
                }
            }
        }
        .fileImporter(
            isPresented: $showPicker,
            allowedContentTypes: [.folder],
            allowsMultipleSelection: true
        ) { result in
            if case .success(let urls) = result {
                onAdd(urls)
            }
        }
    }
}
