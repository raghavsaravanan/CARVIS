import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Supplies a current access token, refreshing it when needed; `forceRefresh` after a 401.
/// Throws `V1.Failure.unauthorized` when there is no session left.
protocol AccessTokenProvider: Sendable {
    func accessToken(forceRefresh: Bool) async throws -> String
}

/// The one HTTP client for `/v1` (05-api-v1.md "Conventions"): bearer token, `X-Client-Version`,
/// `X-Workspace-Id` on workspace-scoped routes, timeouts, the error envelope. A 401 gets exactly one
/// retry with a refreshed token, and only for requests that are safe to repeat (GET, or a request with an
/// `Idempotency-Key`); a non-idempotent request such as a call start is never sent twice. Pass a key only to
/// routes that honour it (05-api-v1.md); `POST /v1/conversations/{id}/calls` ignores one, so never send it there.
nonisolated struct V1Client: Sendable {
    enum Method: String, Sendable { case get = "GET", post = "POST", patch = "PATCH", put = "PUT", delete = "DELETE" }

    let baseURL: URL
    let tokens: AccessTokenProvider
    let clientVersion: String
    var session: URLSession = .shared
    var timeout: TimeInterval = 20
    /// Which sign-in session each request belongs to; shared by every copy of this client.
    var sessions = SessionLedger()

    /// Sends a request and decodes a JSON body. `workspace` is sent as `X-Workspace-Id` (never authority).
    func send<Response: Decodable>(_ method: Method, _ path: String, query: [URLQueryItem] = [],
                                   body: Encodable? = nil, workspace: String? = nil, idempotencyKey: String? = nil,
                                   timeout: TimeInterval? = nil, as type: Response.Type = Response.self) async throws -> Response {
        let data = try await sendRaw(method, path, query: query, body: body, workspace: workspace,
                                     idempotencyKey: idempotencyKey, timeout: timeout)
        do {
            return try JSONDecoder().decode(Response.self, from: data)
        } catch {
            throw V1.Failure.malformedResponse
        }
    }

    /// For responses without a body (204).
    func sendEmpty(_ method: Method, _ path: String, body: Encodable? = nil, workspace: String? = nil,
                   idempotencyKey: String? = nil) async throws {
        _ = try await sendRaw(method, path, body: body, workspace: workspace, idempotencyKey: idempotencyKey)
    }

    func sendRaw(_ method: Method, _ path: String, query: [URLQueryItem] = [], body: Encodable? = nil,
                 workspace: String? = nil, idempotencyKey: String? = nil, timeout: TimeInterval? = nil) async throws -> Data {
        let sentIn = sessions.current
        do {
            return try await sendOnce(method, path, query: query, body: body, workspace: workspace,
                                      idempotencyKey: idempotencyKey, timeout: timeout)
        } catch V1.Failure.unauthorized {
            // Recorded under the session the request was sent in: a late 401 of an ended session ends nothing.
            sessions.recordUnauthorized(sentIn: sentIn)
            throw V1.Failure.unauthorized
        }
    }

    private func sendOnce(_ method: Method, _ path: String, query: [URLQueryItem], body: Encodable?,
                          workspace: String?, idempotencyKey: String?, timeout: TimeInterval?) async throws -> Data {
        let repeatable = method == .get || idempotencyKey != nil
        var token = try await tokens.accessToken(forceRefresh: false)
        var attempt = 0
        while true {
            let request = try makeRequest(method, path, query: query, body: body, workspace: workspace,
                                          idempotencyKey: idempotencyKey, token: token, timeout: timeout ?? self.timeout)
            let (data, response): (Data, URLResponse)
            do {
                (data, response) = try await session.data(for: request)
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                throw V1.Failure.transport
            }
            guard let http = response as? HTTPURLResponse else { throw V1.Failure.transport }
            if (200...299).contains(http.statusCode) { return data }
            if http.statusCode == 401, repeatable, attempt == 0 {
                attempt += 1
                token = try await tokens.accessToken(forceRefresh: true)
                continue
            }
            throw V1.Failure.from(status: http.statusCode, body: data)
        }
    }

    func makeRequest(_ method: Method, _ path: String, query: [URLQueryItem] = [], body: Encodable?,
                     workspace: String?, idempotencyKey: String?, token: String, timeout: TimeInterval) throws -> URLRequest {
        guard path.hasPrefix("/v1/"), !path.contains(".."),
              var components = URLComponents(url: baseURL.appendingPathComponent(String(path.dropFirst())),
                                             resolvingAgainstBaseURL: false) else {
            throw V1.Failure.malformedResponse
        }
        if !query.isEmpty { components.queryItems = query }
        guard let url = components.url else { throw V1.Failure.malformedResponse }
        var request = URLRequest(url: url)
        request.httpMethod = method.rawValue
        request.timeoutInterval = timeout
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue(clientVersion, forHTTPHeaderField: "X-Client-Version")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let workspace { request.setValue(workspace, forHTTPHeaderField: "X-Workspace-Id") }
        if let idempotencyKey { request.setValue(idempotencyKey, forHTTPHeaderField: "Idempotency-Key") }
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(AnyEncodable(body))
        }
        return request
    }
}

private struct AnyEncodable: Encodable {
    let value: Encodable
    init(_ value: Encodable) { self.value = value }
    func encode(to encoder: Encoder) throws { try value.encode(to: encoder) }
}

/// The sign-in sessions of one app run, as the `/v1` client sees them. `SessionStore` ends a session with `end()` (sign-out,
/// or an account dropped on a failed load). A 401 is recorded only when its request was sent in the current session, and
/// `takeUnauthorized()` lets only such a 401 end the session, once: a reply from an earlier session never signs out the
/// one that started since.
nonisolated final class SessionLedger: @unchecked Sendable {
    private let lock = NSLock()
    private var epoch = 0
    private var unauthorized = false

    /// The current session's number; a request reads it before it is sent.
    var current: Int {
        lock.lock(); defer { lock.unlock() }
        return epoch
    }

    func end() {
        lock.lock(); defer { lock.unlock() }
        epoch += 1
        unauthorized = false
    }

    func recordUnauthorized(sentIn: Int) {
        lock.lock(); defer { lock.unlock() }
        if sentIn == epoch { unauthorized = true }
    }

    /// True when a request of the current session got a 401 not yet acted on; acting on it clears it.
    func takeUnauthorized() -> Bool {
        lock.lock(); defer { lock.unlock() }
        defer { unauthorized = false }
        return unauthorized
    }
}
