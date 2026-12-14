import Foundation

private enum FixtureFailure: Error { case failed(String) }

/// Resolve inert files inside a disposable app. Never start an interpreter.
@main
private struct RuntimeManifestChecks {
    static func main() throws {
        let files = FileManager.default
        let temp = files.temporaryDirectory.appending(path: "andantino-runtime-" + UUID().uuidString)
        try files.createDirectory(at: temp, withIntermediateDirectories: true)
        defer { try? files.removeItem(at: temp) }

        let app = temp.appending(path: "Test App.app")
        let contents = app.appending(path: "Contents")
        let resources = contents.appending(path: "Resources")
        let runtime = resources.appending(path: "runtime")
        let manifest = runtime.appending(path: "python-bin")
        let python = runtime.appending(path: "python")
        let distribution = python.appending(path: "cpython-3.11.15-macos-aarch64-none")
        let bin = distribution.appending(path: "bin")
        let executable = bin.appending(path: "python3.11")
        let relative = "python/cpython-3.11.15-macos-aarch64-none/bin/python3.11"
        let profile = temp.appending(path: "Profile")

        func resolve(_ root: URL) throws -> EngineRuntime {
            try Engine.resolveRuntime(environment: [:], resources: root, appSupport: profile)
        }
        func reject(_ reason: String) throws {
            do {
                _ = try resolve(resources)
                throw FixtureFailure.failed("Accepted " + reason)
            } catch EngineError.invalidBundledRuntime { }
        }
        func checkBundled(_ root: URL, _ expected: URL) throws {
            let selected = try resolve(root)
            guard selected.setup == nil,
                  selected.python.pathComponents == expected.resolvingSymlinksInPath().pathComponents else {
                throw FixtureFailure.failed("Wrong bundled interpreter")
            }
        }
        func writeManifest(_ value: String) throws {
            try Data(value.utf8).write(to: manifest)
        }

        try files.createDirectory(at: resources, withIntermediateDirectories: true)
        let legacy = try resolve(resources)
        guard legacy.setup != nil, legacy.python == profile.appending(path: "runtime/venv/bin/python") else {
            throw FixtureFailure.failed("Missing legacy setup for an unfrozen build")
        }
        try files.createDirectory(at: runtime, withIntermediateDirectories: false)
        try reject("missing manifest")
        try writeManifest(relative + "\n")
        try reject("missing interpreter")
        try files.createDirectory(at: executable, withIntermediateDirectories: true)
        try reject("directory in place of interpreter")
        try files.removeItem(at: executable)
        try Data("fixture".utf8).write(to: executable)
        try files.setAttributes([.posixPermissions: 0o600], ofItemAtPath: executable.path(percentEncoded: false))
        try reject("non-executable file")
        try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path(percentEncoded: false))
        try checkBundled(resources, executable)

        for item in [contents, resources, runtime, manifest, python, distribution, bin, executable] {
            let held = temp.appending(path: "held")
            try files.moveItem(at: item, to: held)
            try files.createSymbolicLink(at: item, withDestinationURL: held)
            try reject("symbolic link at " + item.lastPathComponent)
            try files.removeItem(at: item)
            try files.moveItem(at: held, to: item)
        }
        try checkBundled(resources, executable)

        try files.copyItem(at: executable, to: bin.appending(path: "python3"))
        for value in ["", relative + "\n" + relative, "python/cpython-3.11.15-macos-aarch64-none/bin/python3"] {
            try writeManifest(value)
            try reject("unsupported manifest")
        }
        let overrides = ["ANDANTINO_PYTHON": executable.path(percentEncoded: false),
                         "ANDANTINO_ENGINE": resources.path(percentEncoded: false)]
        let explicit = try Engine.resolveRuntime(environment: overrides, resources: resources, appSupport: profile)
        guard explicit.setup == nil, explicit.python.pathComponents == executable.pathComponents else {
            throw FixtureFailure.failed("Developer override was ignored")
        }

        let updated = "python/cpython-3.11.16-macos-aarch64-none/bin/python3.11"
        try files.moveItem(at: distribution, to: python.appending(path: "cpython-3.11.16-macos-aarch64-none"))
        try writeManifest(updated + "\n")
        let moved = temp.appending(path: "Relocated App.app")
        try files.moveItem(at: app, to: moved)
        let movedResources = moved.appending(path: "Contents/Resources", directoryHint: .isDirectory)
        try checkBundled(movedResources, movedResources.appending(path: "runtime/" + updated))
        print("Bundled runtime checks passed")
    }
}
