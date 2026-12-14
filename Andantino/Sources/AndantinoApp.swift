import CryptoKit
import SwiftUI

/// One copy at a time: a second one would start a second engine over the same
/// index. The second copy brings the first one forward and quits.
final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationWillFinishLaunching(_ notification: Notification) {
        // Unit tests are hosted in the app and may run beside an installed copy.
        guard ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] == nil,
              let bundleID = Bundle.main.bundleIdentifier else { return }
        let others = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID)
            .filter { $0 != NSRunningApplication.current }
        if let first = others.first {
            first.activate()
            NSApp.terminate(nil)
        }
    }
}

@main
struct AndantinoApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var vm = Self.makeViewModel()

    /// The clean-machine smoke supplies a dedicated writable profile. The normal
    /// application starts with its existing saved settings and index.
    private static func makeViewModel() -> SearchViewModel {
        guard let path = ProcessInfo.processInfo.environment["ANDANTINO_LOCAL_TEST_PROFILE"],
              path.hasPrefix("/"), path != "/" else { return SearchViewModel() }
        let profile = URL(filePath: path, directoryHint: .isDirectory)
            .standardizedFileURL.resolvingSymlinksInPath()
        let digest = SHA256.hash(data: Data(profile.path(percentEncoded: false).utf8))
        let name = "com.sipyourdrink.andantino.smoke." + digest.map { String(format: "%02x", $0) }.joined()
        guard let defaults = UserDefaults(suiteName: name) else {
            preconditionFailure("The smoke profile could not be initialized")
        }
        return SearchViewModel(engine: Engine(appSupport: profile), defaults: defaults)
    }

    var body: some Scene {
        Window("Andantino", id: "main") {
            SearchView(vm: vm)
                .frame(minWidth: 480, idealWidth: 640, minHeight: 400, idealHeight: 600)
                .task {
                    // Unit tests are hosted in the app and start their own engine.
                    guard ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] == nil else { return }
                    vm.startPollingStatus()
                    await vm.startEngine()
                }
        }
        .defaultSize(width: 640, height: 600)
        .commands {
            CommandGroup(replacing: .appInfo) {
                Button("About Andantino") {
                    // AppKit reads the marketing version from CFBundleShortVersionString.
                    // Keep the internal build number out of the About panel.
                    NSApp.orderFrontStandardAboutPanel(options: [.version: ""])
                }
            }
        }

        MenuBarExtra {
            VStack(alignment: .leading, spacing: 4) {
                Text(vm.serverOnline ? String(localized: "\(vm.docCount) docs indexed") : vm.engineState.label)
                if vm.isIndexing {
                    Text("Indexing…")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal)

            Divider()

            Button("Open Andantino") {
                NSApp.activate()
                if let window = NSApp.windows.first(where: { $0.title == "Andantino" }) {
                    window.makeKeyAndOrderFront(nil)
                }
            }
            .keyboardShortcut("o")

            Divider()

            Button("Quit Andantino") {
                NSApplication.shared.terminate(nil)
            }
            .keyboardShortcut("q")
        } label: {
            Image("MenuBarMark")
                .renderingMode(.template)
                .resizable()
                .scaledToFit()
                .frame(width: 18, height: 18)
                .accessibilityLabel("Andantino")
        }

        Settings {
            SettingsView(vm: vm)
        }
    }
}
