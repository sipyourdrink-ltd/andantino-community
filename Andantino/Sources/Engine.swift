import CryptoKit
import Foundation

/// Where the search engine's code and interpreter come from.
struct EngineRuntime: Equatable, Sendable {
    let python: URL
    let engineDir: URL
    /// Set when the interpreter is the app's own runtime, built by the bundled
    /// uv from the engine's pinned requirements on first launch.
    let setup: Setup?

    struct Setup: Equatable, Sendable {
        let uv: URL
        let requirements: URL
        let venv: URL
        let pythonInstallDir: URL
    }
}

/// One engine process and its native client share this capability in memory.
/// A stopped or exited process invalidates every client that retained it.
final class EngineCredential: @unchecked Sendable {
    private let lock = NSLock()
    private var token: String?

    init() {
        token = SymmetricKey(size: .bits256).withUnsafeBytes { bytes in
            bytes.map { String(format: "%02x", $0) }.joined()
        }
    }

    var authorizationValue: String? {
        lock.lock()
        defer { lock.unlock() }
        return token.map { "Bearer \($0)" }
    }

    var bootstrapLine: Data? {
        lock.lock()
        defer { lock.unlock() }
        return token.map { Data(($0 + "\n").utf8) }
    }

    func invalidate() {
        lock.lock()
        defer { lock.unlock() }
        token = nil
    }
}

struct EngineConnection: Sendable {
    let port: Int
    let credential: EngineCredential
}

enum EngineState: Equatable, Sendable {
    case starting
    /// First launch, or the engine's requirements changed: building the runtime.
    case installing
    case running(port: Int)
    case failed(String)
}

enum EngineError: Error, LocalizedError, Equatable {
    case notBundled
    case invalidBundledRuntime
    case setupFailed(step: String, status: Int32, log: String)
    case exited(status: Int32, log: String)

    var errorDescription: String? {
        switch self {
        // Shown to the user as is: what happened and what to do first, then
        // the step, exit status and log path someone helping them will ask for.
        case .notBundled:
            String(localized: "This copy of Andantino has no search engine inside. Download Andantino again.")
        case .invalidBundledRuntime:
            String(localized: "The bundled Python runtime is incomplete or invalid. Reinstall Andantino.")
        case .setupFailed(let step, let status, let log):
            String(localized: "Search could not be set up. The first launch downloads its parts, so check the internet connection and click Try Again.\n\(step) · exit \(Int(status)) · \(log)")
        case .exited(let status, let log):
            String(localized: "The search engine stopped while starting. Click Try Again; if it stops again, the log says why.\nexit \(Int(status)) · \(log)")
        }
    }
}

/// Starts the local search server (kb_serve.py) on a free port and stops it
/// with the app.
///
/// The interpreter is, in order: ANDANTINO_PYTHON + ANDANTINO_ENGINE from the
/// environment or the app's defaults (a developer checkout), or the runtime
/// under Application Support built from the bundled engine's
/// requirements-app.txt. The index lives in Application Support/kb; the
/// server's stderr goes to Application Support/logs/engine.log.
/// Collects bytes until the first newline and resumes the waiting caller once.
private final class LineReader: @unchecked Sendable {
    private let lock = NSLock()
    private var buffer = Data()
    private var continuation: CheckedContinuation<String?, Never>?

    init(_ continuation: CheckedContinuation<String?, Never>) {
        self.continuation = continuation
    }

    func append(_ data: Data) {
        lock.lock()
        defer { lock.unlock() }
        guard continuation != nil else { return }
        buffer.append(data)
        if let newline = buffer.firstIndex(of: UInt8(ascii: "\n")) {
            resume(String(decoding: buffer[..<newline], as: UTF8.self))
        }
    }

    func finish(_ line: String?) {
        lock.lock()
        defer { lock.unlock() }
        resume(line)
    }

    private func resume(_ line: String?) {
        continuation?.resume(returning: line)
        continuation = nil
    }
}

@MainActor
final class Engine {
    nonisolated static let overrideKeys = ["ANDANTINO_PYTHON", "ANDANTINO_ENGINE"]
    nonisolated static let markerName = ".andantino-requirements.sha256"

    nonisolated static var defaultAppSupport: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appending(path: "Andantino", directoryHint: .isDirectory)
    }

    let appSupport: URL
    private var process: Process?
    private var serverLog: FileHandle?
    private var credential: EngineCredential?

    init(appSupport: URL = Engine.defaultAppSupport) {
        self.appSupport = appSupport
    }

    var kbRoot: URL { appSupport.appending(path: "kb", directoryHint: .isDirectory) }
    var logURL: URL { appSupport.appending(path: "logs/engine.log") }

    // MARK: - Pure parts (tested)

    nonisolated static func resolveRuntime(environment: [String: String], resources: URL?,
                                           appSupport: URL) throws -> EngineRuntime {
        if let python = environment["ANDANTINO_PYTHON"], let engine = environment["ANDANTINO_ENGINE"] {
            return EngineRuntime(python: URL(filePath: python),
                                 engineDir: URL(filePath: engine, directoryHint: .isDirectory),
                                 setup: nil)
        }
        guard let resources else { throw EngineError.notBundled }
        let engine = resources.appending(path: "engine", directoryHint: .isDirectory)

        if let python = try bundledInterpreter(in: resources) {
            return EngineRuntime(python: python, engineDir: engine, setup: nil)
        }

        // Fallback: build on first launch (legacy / dev builds without freeze).
        let runtime = appSupport.appending(path: "runtime", directoryHint: .isDirectory)
        let venv = runtime.appending(path: "venv", directoryHint: .isDirectory)
        return EngineRuntime(
            python: venv.appending(path: "bin/python"),
            engineDir: engine,
            setup: .init(uv: resources.appending(path: "bin/uv"),
                         requirements: engine.appending(path: "requirements-app.txt"),
                         venv: venv,
                         pythonInstallDir: runtime.appending(path: "python", directoryHint: .isDirectory)))
    }

    /// Only a build without Resources/runtime uses the legacy installer.
    nonisolated private static func bundledInterpreter(in resources: URL) throws -> URL? {
        let files = FileManager.default
        // Resolve the app's installation location, then check each component
        // without a trailing slash so attributesOfItem reports links as links.
        func child(_ parent: URL, _ name: String, _ type: FileAttributeType = .typeDirectory) throws -> URL {
            let url = parent.appending(component: name, directoryHint: .notDirectory)
            guard let attributes = try? files.attributesOfItem(atPath: url.path(percentEncoded: false)),
                  attributes[.type] as? FileAttributeType == type else {
                throw EngineError.invalidBundledRuntime
            }
            return url
        }

        let contents = resources.deletingLastPathComponent()
        let app = contents.deletingLastPathComponent().resolvingSymlinksInPath()
        let root = try child(child(app, contents.lastPathComponent), resources.lastPathComponent)
        guard let entries = try? files.contentsOfDirectory(atPath: root.path(percentEncoded: false)) else {
            throw EngineError.invalidBundledRuntime
        }
        guard entries.contains("runtime") else { return nil }

        let runtime = try child(root, "runtime")
        let manifest = try child(runtime, "python-bin", .typeRegular)
        // The packager writes one relative path. Only the numeric patch varies.
        let layout = #/python/cpython-3\.11\.(0|[1-9][0-9]*)-macos-aarch64-none/bin/python3\.11\n?/#
        guard let text = try? String(contentsOf: manifest, encoding: .utf8),
              let match = text.wholeMatch(of: layout), let patch = UInt(match.1) else {
            throw EngineError.invalidBundledRuntime
        }
        let python = try child(runtime, "python")
        let distribution = try child(python, "cpython-3.11.\(patch)-macos-aarch64-none")
        let bin = try child(distribution, "bin")
        let executable = try child(bin, "python3.11", .typeRegular)
        guard files.isExecutableFile(atPath: executable.path(percentEncoded: false)) else {
            throw EngineError.invalidBundledRuntime
        }
        return executable
    }

    /// The port from kb_serve's first stdout line.
    nonisolated static func port(fromLine line: String) -> Int? {
        guard let match = line.firstMatch(of: #/http://127\.0\.0\.1:(\d+)/#) else { return nil }
        guard let port = Int(match.1), (1...65535).contains(port) else { return nil }
        return port
    }

    nonisolated static func digest(of file: URL) throws -> String {
        SHA256.hash(data: try Data(contentsOf: file)).map { String(format: "%02x", $0) }.joined()
    }

    /// True until the runtime exists and was built from these exact requirements.
    nonisolated static func needsInstall(_ setup: EngineRuntime.Setup, python: URL) -> Bool {
        let marker = setup.venv.appending(path: markerName)
        guard FileManager.default.fileExists(atPath: python.path(percentEncoded: false)),
              let built = try? String(contentsOf: marker, encoding: .utf8),
              let want = try? digest(of: setup.requirements) else { return true }
        return built.trimmingCharacters(in: .whitespacesAndNewlines) != want
    }

    /// A Finder-launched app gets PATH=/usr/bin:/bin:/usr/sbin:/sbin; the engine
    /// needs Homebrew's pdftotext (and ollama, when it is installed).
    nonisolated static func childEnvironment(_ base: [String: String]) -> [String: String] {
        var env = base
        env["PATH"] = (["/opt/homebrew/bin", "/usr/local/bin"] + [base["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"])
            .joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONWARNINGS"] = "ignore::DeprecationWarning"
        env.removeValue(forKey: "KB_ROOT")  // --kb-root is the only source of the root
        for key in overrideKeys { env.removeValue(forKey: key) }
        return env
    }

    // MARK: - Lifecycle

    /// Builds the runtime when needed and starts one authenticated local session.
    func start(environment suppliedEnvironment: [String: String]? = nil,
               onInstall: () -> Void = {}) async throws -> EngineConnection {
        var environment = suppliedEnvironment ?? ProcessInfo.processInfo.environment
        for key in Self.overrideKeys where environment[key] == nil {
            environment[key] = UserDefaults.standard.string(forKey: key)
        }
        let runtime = try Self.resolveRuntime(environment: environment,
                                              resources: Bundle.main.resourceURL,
                                              appSupport: appSupport)
        let log = try openLog()
        defer { try? log.close() }

        if let setup = runtime.setup, Self.needsInstall(setup, python: runtime.python) {
            onInstall()
            try await install(setup, python: runtime.python, log: log)
        }

        stop()
        try FileManager.default.createDirectory(at: kbRoot, withIntermediateDirectories: true)
        let server = Process()
        server.executableURL = runtime.python
        server.arguments = [runtime.engineDir.appending(path: "kb_serve.py").path(percentEncoded: false),
                            "--port", "0", "--kb-root", kbRoot.path(percentEncoded: false),
                            "--auth-stdin"]
        var child = Self.childEnvironment(environment)
        let hub = runtime.engineDir.deletingLastPathComponent().appending(path: "models")
        if FileManager.default.fileExists(atPath: hub.path(percentEncoded: false)) {
            child["HF_HUB_CACHE"] = hub.path(percentEncoded: false)
            child["HF_HUB_OFFLINE"] = "1"
            child["TRANSFORMERS_OFFLINE"] = "1"
            child["PYTHONDONTWRITEBYTECODE"] = "1"
        }
        server.environment = child
        let credential = EngineCredential()
        let input = Pipe()
        defer {
            try? input.fileHandleForReading.close()
            try? input.fileHandleForWriting.close()
        }
        guard let bootstrap = credential.bootstrapLine else {
            throw EngineError.exited(status: -1, log: logURL.path(percentEncoded: false))
        }
        // Preload a short, private pipe before starting the child. No credential
        // appears in process arguments, the environment, stdout or engine.log.
        try input.fileHandleForWriting.write(contentsOf: bootstrap)
        try input.fileHandleForWriting.close()
        server.standardInput = input
        let stdout = Pipe()
        server.standardOutput = stdout
        let serverLog = try openLog()
        server.standardError = serverLog
        self.serverLog = serverLog
        self.credential = credential
        server.terminationHandler = { _ in credential.invalidate() }
        do {
            try server.run()
        } catch {
            stop()
            throw error
        }
        process = server

        if let line = await Self.firstLine(of: stdout.fileHandleForReading),
           let port = Self.port(fromLine: line), process === server, server.isRunning,
           credential.authorizationValue != nil {
            return EngineConnection(port: port, credential: credential)
        }
        if process === server { stop() }
        credential.invalidate()
        throw EngineError.exited(status: server.isRunning ? -1 : server.terminationStatus,
                                 log: logURL.path(percentEncoded: false))
    }

    /// The first line the server writes, or nil at end of file. Reading goes on
    /// after it (and is discarded) so the pipe never fills and blocks the server.
    /// `FileHandle.bytes.lines` is not used: on a pipe it held the line back.
    nonisolated static func firstLine(of handle: FileHandle) async -> String? {
        await withCheckedContinuation { continuation in
            let reader = LineReader(continuation)
            handle.readabilityHandler = { h in
                let data = h.availableData
                if data.isEmpty {
                    h.readabilityHandler = nil
                    reader.finish(nil)
                } else {
                    reader.append(data)
                }
            }
        }
    }

    func stop() {
        credential?.invalidate()
        credential = nil
        if let process, process.isRunning { process.terminate() }
        process = nil
        try? serverLog?.close()
        serverLog = nil
    }

    private func install(_ setup: EngineRuntime.Setup, python: URL, log: FileHandle) async throws {
        var env = Self.childEnvironment(ProcessInfo.processInfo.environment)
        env["UV_PYTHON_INSTALL_DIR"] = setup.pythonInstallDir.path(percentEncoded: false)
        let steps: [(String, [String])] = [
            ("uv venv", ["venv", "--allow-existing", "--python", "3.11", "--python-preference", "only-managed",
                         setup.venv.path(percentEncoded: false)]),
            ("uv pip install", ["pip", "install", "--python", python.path(percentEncoded: false),
                                "-r", setup.requirements.path(percentEncoded: false)]),
        ]
        for (name, args) in steps {
            let status = try await Self.run(setup.uv, args, environment: env, log: log)
            guard status == 0 else {
                throw EngineError.setupFailed(step: name, status: status, log: logURL.path(percentEncoded: false))
            }
        }
        try Self.digest(of: setup.requirements)
            .write(to: setup.venv.appending(path: Self.markerName), atomically: true, encoding: .utf8)
    }

    private func openLog() throws -> FileHandle {
        try FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(),
                                                withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: logURL.path(percentEncoded: false)) {
            FileManager.default.createFile(atPath: logURL.path(percentEncoded: false), contents: nil)
        }
        let handle = try FileHandle(forWritingTo: logURL)
        try handle.seekToEnd()
        return handle
    }

    nonisolated private static func run(_ executable: URL, _ arguments: [String],
                                        environment: [String: String], log: FileHandle) async throws -> Int32 {
        try await withCheckedThrowingContinuation { continuation in
            let p = Process()
            p.executableURL = executable
            p.arguments = arguments
            p.environment = environment
            p.standardOutput = log
            p.standardError = log
            p.terminationHandler = { continuation.resume(returning: $0.terminationStatus) }
            do {
                try p.run()
            } catch {
                continuation.resume(throwing: error)
            }
        }
    }
}
