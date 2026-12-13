import SwiftUI

struct SettingsView: View {
    @Bindable var vm: SearchViewModel

    var body: some View {
        Form {
            Section("Search engine") {
                HStack(spacing: 8) {
                    BrandImage(artwork: .mark, size: 24)
                    Text(vm.engineState.label)
                }
                if case .failed = vm.engineState {
                    Button("Try Again") {
                        Task { await vm.startEngine() }
                    }
                }
            }

            Section("Folders") {
                FolderPicker(
                    folders: vm.folders,
                    onAdd: { urls in Task { await vm.addFolders(urls) } },
                    onRemove: { vm.removeFolder($0) }
                )
            }
        }
        .formStyle(.grouped)
        .tint(Theme.accent)
        .frame(width: 440, height: 320)
    }
}

extension EngineState {
    var label: String {
        switch self {
        case .starting: String(localized: "Starting…")
        case .installing: String(localized: "Setting up search (first launch, a few minutes)…")
        case .running: String(localized: "Running on this Mac")
        case .failed(let message): message
        }
    }
}
