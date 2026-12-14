import Foundation
import Darwin

private enum FixtureFailure: Error { case failed(String) }

private func check(_ condition: Bool, _ message: String) throws {
    if !condition { throw FixtureFailure.failed(message) }
}

/// No task is sent to URLSession and no network listener is created.
private actor FakeSession: URLSessionProtocol {
    private(set) var requests: [URLRequest] = []
    private var indexStatuses = [202, 409, 202]

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        requests.append(request)
        let path = request.url!.path
        let body: String
        let status: Int
        switch path {
        case "/api/search": (body, status) = (#"{"hits":[]}"#, 200)
        case "/api/grounding": (body, status) = (#"{"grounding":{"fixture":1}}"#, 200)
        case "/api/status": (body, status) = (#"{"indexing":false,"doc_count":1}"#, 200)
        case "/api/library-readiness": (body, status) = (#"{"ready":1,"skipped":[]}"#, 200)
        case "/api/index": (body, status) = ("{}", indexStatuses.removeFirst())
        default: throw FixtureFailure.failed("unexpected request path")
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: status,
                                       httpVersion: "HTTP/1.1", headerFields: nil)!
        return (Data(body.utf8), response)
    }
}

@main
private struct APIAuthChecks {
    /// A deadline is a failure bound, never a delay used to assume readiness.
    @MainActor
    private static func start(_ engine: Engine, environment: [String: String]) async throws -> EngineConnection {
        try await withThrowingTaskGroup(of: EngineConnection.self) { group in
            group.addTask { try await engine.start(environment: environment) }
            group.addTask {
                try await Task.sleep(for: .seconds(10))
                await engine.stop()
                throw FixtureFailure.failed("synthetic engine startup exceeded its deadline")
            }
            defer { group.cancelAll() }
            guard let connection = try await group.next() else {
                throw FixtureFailure.failed("synthetic engine startup produced no result")
            }
            return connection
        }
    }

    @MainActor
    private static func waitUntil(_ message: String, condition: () -> Bool) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(5))
        while !condition() {
            try check(clock.now < deadline, message)
            try await Task.sleep(for: .milliseconds(10))
        }
    }

    private static func pid(at file: URL) throws -> pid_t {
        let text = try String(contentsOf: file, encoding: .utf8)
        guard let value = Int32(text), value > 0 else {
            throw FixtureFailure.failed("synthetic child did not publish a valid PID")
        }
        return value
    }

    private static func hasExited(_ pid: pid_t) -> Bool {
        kill(pid, 0) == -1 && errno == ESRCH
    }

    @MainActor
    static func main() async throws {
        let manager = FileManager.default
        let temporary = manager.temporaryDirectory.appending(path: "andantino-api-auth-" + UUID().uuidString)
        try manager.createDirectory(at: temporary, withIntermediateDirectories: true)
        defer { try? manager.removeItem(at: temporary) }

        // A synthetic engine consumes the private bootstrap and reports a port;
        // it never opens that port or imports the real engine, index or models.
        let script = #"""
        import os, re, signal, sys
        from pathlib import Path
        if "--auth-stdin" not in sys.argv:
            raise SystemExit("private bootstrap flag missing")
        message = sys.stdin.read(66)
        sys.stdin.close()
        if not re.fullmatch(r"[0-9a-f]{64}\n", message):
            raise SystemExit("invalid private bootstrap")
        key = message[:-1]
        if any(key in item for item in sys.argv) or any(key in item for item in os.environ.values()):
            raise SystemExit("bootstrap escaped its private pipe")
        # Only synthetic control metadata is written, never the capability.
        Path(os.environ["FIXTURE_PID_PATH"]).write_text(str(os.getpid()), encoding="ascii")
        if os.environ.get("FIXTURE_EXIT_BEFORE_READY") == "1":
            raise SystemExit(23)
        signal.signal(signal.SIGUSR1, lambda *_: sys.exit(0))
        print("Serving KB search on http://127.0.0.1:43121", flush=True)
        signal.pause()
        """#
        try script.write(to: temporary.appending(path: "kb_serve.py"), atomically: true, encoding: .utf8)
        let python = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "/usr/bin/python3"
        let pidFile = temporary.appending(path: "synthetic-child.pid")
        let environment = [
            "ANDANTINO_PYTHON": python,
            "ANDANTINO_ENGINE": temporary.path(percentEncoded: false),
            "PATH": "/usr/bin:/bin",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "FIXTURE_PID_PATH": pidFile.path(percentEncoded: false),
        ]
        let engine = Engine(appSupport: temporary.appending(path: "profile"))
        defer { engine.stop() }
        let first = try await start(engine, environment: environment)
        let firstPID = try pid(at: pidFile)
        try check(first.port == 43121, "fixture port was not read")
        guard let firstHeader = first.credential.authorizationValue else {
            throw FixtureFailure.failed("engine did not retain its live credential")
        }
        try check(firstHeader.hasPrefix("Bearer ") && firstHeader.count == 71, "invalid credential encoding")
        let session = FakeSession()
        let client = APIClient(port: first.port, credential: first.credential, session: session)
        let folder = temporary.appending(path: "Synthetic documents")

        _ = try await client.status()
        _ = try await client.search(query: "fixture", folder: folder)
        _ = try await client.grounding(query: "fixture", folder: folder)
        _ = try await client.libraryReadiness(folder: folder)
        try await client.index(folder: folder)
        do {
            try await client.index(folder: folder)
            throw FixtureFailure.failed("busy indexing did not remain a conflict")
        } catch APIError.badStatus(409) { }
        try await client.index(folder: folder)

        let requests = await session.requests
        try check(requests.count == 7, "expected five routes plus busy/retry requests")
        for request in requests {
            try check(request.value(forHTTPHeaderField: "Authorization") == firstHeader,
                      "a route omitted the session capability")
            try check(request.url?.host == "127.0.0.1" && request.url?.port == first.port,
                      "a request escaped its local destination")
            try check(!(request.url!.absoluteString.contains(firstHeader.dropFirst(7))),
                      "a credential was placed in a URL")
            try check(request.cachePolicy == .reloadIgnoringLocalCacheData, "a request permits cached data")
            if request.httpMethod == "POST" {
                let payload = try JSONDecoder().decode([String: String].self, from: request.httpBody!)
                try check(payload == ["folder": folder.path(percentEncoded: false)], "folder request changed")
            }
        }

        engine.stop()
        try check(first.credential.authorizationValue == nil && first.credential.bootstrapLine == nil,
                  "stop did not clear the shared credential")
        do {
            _ = try await client.status()
            throw FixtureFailure.failed("a retained client survived engine stop")
        } catch APIError.serverUnreachable { }
        let requestsAfterStop = await session.requests
        try check(requestsAfterStop.count == requests.count, "a stopped client sent a request")
        try await waitUntil("stopped synthetic child remained alive") { hasExited(firstPID) }

        let second = try await start(engine, environment: environment)
        let secondPID = try pid(at: pidFile)
        try check(second.credential.authorizationValue != nil && second.credential.authorizationValue != firstHeader,
                  "restart reused the previous capability")
        try check(first.credential.authorizationValue == nil, "restart revived a stale client")
        engine.stop()
        try await waitUntil("restarted synthetic child was not cleaned up") { hasExited(secondPID) }

        // Readiness is explicit: the child installs its signal handler and
        // publishes its PID before writing the first stdout line. Its own exit
        // must invalidate the credential without Engine.stop() doing that work.
        let independent = try await start(engine, environment: environment)
        let independentPID = try pid(at: pidFile)
        let independentSession = FakeSession()
        let retained = APIClient(port: independent.port, credential: independent.credential,
                                 session: independentSession)
        _ = try await retained.status()
        try check(kill(independentPID, SIGUSR1) == 0, "could not signal the ready synthetic child")
        try await waitUntil("child exit did not invalidate its retained credential") {
            independent.credential.authorizationValue == nil && hasExited(independentPID)
        }
        try check(independent.credential.bootstrapLine == nil, "child exit retained its bootstrap")
        do {
            _ = try await retained.status()
            throw FixtureFailure.failed("a retained client survived independent child exit")
        } catch APIError.serverUnreachable { }
        let afterIndependentExit = await independentSession.requests
        try check(afterIndependentExit.count == 1, "a client sent after its child exited")

        // The same private bootstrap succeeds, but no port/readiness line is
        // emitted. Failure must return, reap the child and permit a later retry.
        var earlyEnvironment = environment
        earlyEnvironment["FIXTURE_EXIT_BEFORE_READY"] = "1"
        do {
            _ = try await start(engine, environment: earlyEnvironment)
            throw FixtureFailure.failed("an engine that exited before readiness was accepted")
        } catch EngineError.exited(status: 23, log: _) { }
        let earlyPID = try pid(at: pidFile)
        try await waitUntil("early-exit synthetic child was not reaped") { hasExited(earlyPID) }
        let recovered = try await start(engine, environment: environment)
        let recoveredPID = try pid(at: pidFile)
        try check(recovered.credential.authorizationValue != nil, "startup failure prevented a clean retry")
        engine.stop()
        try await waitUntil("recovered synthetic child was not cleaned up") { hasExited(recoveredPID) }
        let log = try String(contentsOf: engine.logURL, encoding: .utf8)
        try check(!log.contains(firstHeader.dropFirst(7)), "an engine credential reached its log")

        // Validate the destination before even handing a request to the fake.
        let other = FakeSession()
        let badClient = APIClient(baseURL: URL(string: "http://example.invalid:43121")!,
                                  credential: EngineCredential(), session: other)
        do {
            _ = try await badClient.status()
            throw FixtureFailure.failed("an external destination was accepted")
        } catch APIError.invalidURL { }
        let otherRequests = await other.requests
        try check(otherRequests.isEmpty, "an external request reached the transport")

        let configuration = APIClient.localSession.configuration
        try check(configuration.urlCache == nil && configuration.urlCredentialStorage == nil
                  && configuration.httpCookieStorage == nil && !configuration.httpShouldSetCookies,
                  "the production session persists local API state")
        let redirect = URLRequest(url: URL(string: "http://127.0.0.1:43122/")!)
        let response = HTTPURLResponse(url: URL(string: "http://127.0.0.1:43121/")!,
                                       statusCode: 302, httpVersion: "HTTP/1.1", headerFields: nil)!
        // This suspended task is never resumed; the delegate itself is tested.
        let task = APIClient.localSession.dataTask(with: redirect)
        defer { task.cancel() }
        let next = await LocalSessionDelegate().urlSession(APIClient.localSession, task: task,
                                                         willPerformHTTPRedirection: response, newRequest: redirect)
        try check(next == nil, "the production session allowed a redirect")
        print("API auth checks passed: all five routes, stop/restart, independent exit, early failure/retry, private bootstrap, redirects and destination guard")
    }
}
