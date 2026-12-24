import Foundation

enum APIError: Error, LocalizedError {
    case searchTimedOut
    case invalidURL
    case serverUnreachable
    case badStatus(Int)
    case decodingFailed(Error)

    var errorDescription: String? {
        switch self {
        case .invalidURL, .badStatus, .decodingFailed:
            String(localized: "The search did not work. Try again; if it keeps failing, restart Andantino.")
        case .searchTimedOut:
            String(localized: "Search took too long. Press Return to retry. If you opened the disk image, copy Andantino to Applications first.")
        case .serverUnreachable:
            String(localized: "The search engine is not responding. It may still be starting.")
        }
    }
}

protocol URLSessionProtocol: Sendable {
    func data(for request: URLRequest) async throws -> (Data, URLResponse)
}

extension URLSession: URLSessionProtocol {}

/// The loopback API never redirects. Do not forward a session capability or
/// query to any replacement destination, including another local port.
final class LocalSessionDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest) async -> URLRequest? {
        nil
    }
}

actor APIClient {
    static let searchBudget: TimeInterval = 300
    /// The engine refuses a longer query (MAX_QUERY_CHARS in kb_serve.py).
    static let maxQueryLength = 500
    /// What the engine cuts from both ends of a query, `str.strip` in Python, and U+200B.
    static let querySpace = CharacterSet.whitespacesAndNewlines
        .union(CharacterSet(charactersIn: "\u{1C}"..."\u{1F}"))
    static let localSession: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.urlCache = nil
        configuration.urlCredentialStorage = nil
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: configuration, delegate: LocalSessionDelegate(), delegateQueue: nil)
    }()
    private let baseURL: URL
    private let credential: EngineCredential
    private let session: any URLSessionProtocol

    init(port: Int, credential: EngineCredential, session: any URLSessionProtocol = APIClient.localSession) {
        self.baseURL = URL(string: "http://127.0.0.1:\(port)")!
        self.credential = credential
        self.session = session
    }

    init(baseURL: URL, credential: EngineCredential, session: any URLSessionProtocol) {
        self.baseURL = baseURL
        self.credential = credential
        self.session = session
    }

    func search(query: String, k: Int = 5, folder: URL? = nil) async throws -> SearchResponse {
        let url = try endpoint("/api/search", ["q": query, "k": String(k)], folder: folder)

        // The first search after launch can wait for the engine to load its models.
        let request = URLRequest(url: url, timeoutInterval: Self.searchBudget)
        let (data, response) = try await perform(request)

        guard let http = response as? HTTPURLResponse else { throw APIError.serverUnreachable }
        guard http.statusCode == 200 else { throw APIError.badStatus(http.statusCode) }

        do {
            return try JSONDecoder().decode(SearchResponse.self, from: data)
        } catch {
            throw APIError.decodingFailed(error)
        }
    }

    /// How many indexed passages match each word of `query` that the engine counts:
    /// not common words or ones under three characters. Full-text only, so it
    /// answers in milliseconds; used to test a query re-typed in another layout.
    func grounding(query: String, folder: URL? = nil) async throws -> GroundingResponse {
        let url = try endpoint("/api/grounding", ["q": query], folder: folder)

        let (data, response) = try await perform(URLRequest(url: url, timeoutInterval: 10))
        guard let http = response as? HTTPURLResponse else { throw APIError.serverUnreachable }
        guard http.statusCode == 200 else { throw APIError.badStatus(http.statusCode) }
        do {
            return try JSONDecoder().decode(GroundingResponse.self, from: data)
        } catch {
            throw APIError.decodingFailed(error)
        }
    }

    func status() async throws -> ServerStatus {
        let url = baseURL.appendingPathComponent("/api/status")
        let request = URLRequest(url: url, timeoutInterval: 5)
        let (data, response) = try await perform(request)

        guard let http = response as? HTTPURLResponse else { throw APIError.serverUnreachable }
        guard http.statusCode == 200 else { throw APIError.badStatus(http.statusCode) }

        do {
            return try JSONDecoder().decode(ServerStatus.self, from: data)
        } catch {
            throw APIError.decodingFailed(error)
        }
    }

    func libraryReadiness(folder: URL) async throws -> LibraryReadiness {
        let url = try endpoint("/api/library-readiness", [:], folder: folder)
        let (data, response) = try await perform(URLRequest(url: url, timeoutInterval: 5))
        guard let http = response as? HTTPURLResponse else { throw APIError.serverUnreachable }
        guard http.statusCode == 200 else { throw APIError.badStatus(http.statusCode) }
        do {
            return try JSONDecoder().decode(LibraryReadiness.self, from: data)
        } catch {
            throw APIError.decodingFailed(error)
        }
    }

    /// Starts indexing `folder` on the server (202). 409 means a run is going.
    func index(folder: URL) async throws {
        var request = URLRequest(url: baseURL.appendingPathComponent("/api/index"), timeoutInterval: 10)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(["folder": folder.path(percentEncoded: false)])
        let (_, response) = try await perform(request)

        guard let http = response as? HTTPURLResponse else { throw APIError.serverUnreachable }
        guard http.statusCode == 202 else { throw APIError.badStatus(http.statusCode) }
    }

    /// The address of an API call with its parameters. URLComponents leaves a "+"
    /// in them as it is, and the engine would read that as a space.
    private func endpoint(_ path: String, _ parameters: KeyValuePairs<String, String>, folder: URL?) throws -> URL {
        guard var components = URLComponents(url: baseURL.appendingPathComponent(path), resolvingAgainstBaseURL: false) else {
            throw APIError.invalidURL
        }
        var items = parameters.map { URLQueryItem(name: $0.key, value: $0.value) }
        if let folder {
            items.append(URLQueryItem(name: "folder", value: folder.path(percentEncoded: false)))
        }
        components.queryItems = items
        components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        guard let url = components.url else { throw APIError.invalidURL }
        return url
    }

    private func perform(_ request: URLRequest) async throws -> (Data, URLResponse) {
        guard let url = request.url, url.scheme == "http", url.host == "127.0.0.1",
              url.port == baseURL.port, url.user == nil, url.password == nil else {
            throw APIError.invalidURL
        }
        guard let authorization = credential.authorizationValue else {
            throw APIError.serverUnreachable
        }
        var authenticated = request
        authenticated.setValue(authorization, forHTTPHeaderField: "Authorization")
        authenticated.cachePolicy = .reloadIgnoringLocalCacheData
        do {
            return try await session.data(for: authenticated)
        } catch let error as URLError where error.code == .timedOut && request.url?.lastPathComponent == "search" {
            throw APIError.searchTimedOut
        } catch is URLError {
            throw APIError.serverUnreachable
        }
    }
}
