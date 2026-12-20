#if DEBUG
import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Answers every request to the lab's fixture hosts (`*.lab.carvis.invalid`) from `LabFixtureServer`, after a small
/// latency, and lets every other request through untouched. Registered with `URLProtocol.registerClass` by
/// `LabBackend.install()`, so `URLSession.shared` (V1Client and AuthService's default) reaches it unchanged. Debug only.
nonisolated final class LabURLProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var installed: LabFixtureServer?
    nonisolated(unsafe) private static var latencyOverride: Int?

    static func install(_ server: LabFixtureServer, latency: Int?) {
        lock.lock(); defer { lock.unlock() }
        installed = server
        latencyOverride = latency
    }

    static var server: LabFixtureServer? {
        lock.lock(); defer { lock.unlock() }
        return installed
    }

    private static var latency: Int? {
        lock.lock(); defer { lock.unlock() }
        return latencyOverride
    }

    private let stateLock = NSLock()
    private var pending: DispatchWorkItem?

    override class func canInit(with request: URLRequest) -> Bool {
        server != nil && LabFixtureServer.handles(request.url)
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let server = Self.server, let url = request.url else {
            client?.urlProtocol(self, didFailWithError: URLError(.badURL))
            return
        }
        let lab = LabHTTPRequest(request, body: Self.body(of: request))
        let delay = Self.latency ?? LabFixtureServer.latency(for: lab)
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            switch server.handle(lab) {
            case .offline:
                self.client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            case .response(let status, let body):
                var headers = ["X-Lab-Fixture": "1"]
                if !body.isEmpty { headers["Content-Type"] = "application/json" }
                let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
                self.client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
                if !body.isEmpty { self.client?.urlProtocol(self, didLoad: body) }
                self.client?.urlProtocolDidFinishLoading(self)
            }
        }
        stateLock.lock()
        pending = work
        stateLock.unlock()
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + .milliseconds(max(0, delay)), execute: work)
    }

    override func stopLoading() {
        stateLock.lock(); defer { stateLock.unlock() }
        pending?.cancel()
        pending = nil
    }

    /// URLSession hands a protocol the body as a stream, not as `httpBody`.
    private static func body(of request: URLRequest) -> Data? {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(buffer, count: count)
        }
        return data
    }
}
#endif
