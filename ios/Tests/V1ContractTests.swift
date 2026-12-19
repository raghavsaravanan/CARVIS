import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// swiftc V1Contract.swift V1Client.swift SupabaseAuth.swift this file
/// The `/v1` contract pieces, the sign-in flow and the client's retry rule, with no network.
@main
struct V1ContractTests {
    static func main() async {
        var checks = 0
        func check(_ value: Bool, _ description: String) {
            precondition(value, description)
            checks += 1
        }
        func data(_ text: String) -> Data { Data(text.utf8) }

        // Error envelope → failure, by status first; unknown codes never crash.
        let conflict = data(#"{"error":{"code":"vehicle_version_conflict","message":"x","request_id":"r","retryable":false,"details":{"current_version":"3","n":4}}}"#)
        check(V1.Failure.from(status: 409, body: conflict) == .conflict(code: "vehicle_version_conflict",
                                                                          details: ["current_version": "3"]),
              "409 keeps its code and string details")
        check(V1.Failure.from(status: 401, body: nil) == .unauthorized, "401")
        check(V1.Failure.from(status: 404, body: data("not json")) == .notFound, "404 with junk body")
        check(V1.Failure.from(status: 422, body: nil) == .invalid(code: "validation_failed", details: [:]), "422 default code")
        check(V1.Failure.from(status: 426, body: nil) == .unsupportedClient, "426")
        check(V1.Failure.from(status: 429, body: nil).isRetryable, "429 retryable")
        check(V1.Failure.from(status: 503, body: nil).isRetryable, "503 retryable by default")
        check(!V1.Failure.from(status: 500, body: nil).isRetryable, "500 not retryable by default")
        let retryable = data(#"{"error":{"code":"brain_unavailable","message":"x","retryable":true}}"#)
        check(V1.Failure.from(status: 500, body: retryable) == .unavailable(code: "brain_unavailable", retryable: true),
              "envelope retryable wins")
        check(!V1.Failure.unauthorized.isRetryable && !V1.Failure.notFound.isRetryable, "auth and 404 are final")

        // Client version is always MAJOR.MINOR.PATCH.
        check(V1.clientVersion(from: "1.0") == "1.0.0", "1.0")
        check(V1.clientVersion(from: "2") == "2.0.0", "2")
        check(V1.clientVersion(from: "1.2.3") == "1.2.3", "1.2.3")
        for bad in [nil, "", "1.2.3.4", "1..2", "1.a", "v1", "١.٢"] {
            check(V1.clientVersion(from: bad) == "0.0.0", "invalid version \(bad ?? "nil")")
        }

        // Reads: unknown fields ignored, the simulated marker optional.
        let page = data(#"{"items":[{"id":"w1","kind":"personal","name":"Personal","role":"owner","extra":1},{"id":"w2","kind":"shop","name":"Northline","role":"member","simulated":true}],"next_cursor":null}"#)
        let workspaces = try! JSONDecoder().decode(V1.Page<V1.Workspace>.self, from: page)
        check(workspaces.items.count == 2 && workspaces.nextCursor == nil, "page")
        check(workspaces.items[0].kind == .personal && workspaces.items[0].simulated == nil, "absent simulated is unknown")
        check(workspaces.items[1].simulated == true && workspaces.items[1].role == "member", "simulated shop")
        let me = try! JSONDecoder().decode(V1.Me.self, from: data(#"{"id":"u","email":null,"display_name":"Sam","features":{"feedback_comment":true}}"#))
        check(me.displayName == "Sam" && me.features?.feedbackComment == true && me.email == nil, "me")

        let coverage = try! JSONDecoder().decode(V1.Coverage.self, from: data(#"""
        {"items":[
          {"vehicle":{"make":"simmotors","model":"qzx","year_from":2020,"year_to":2022,"trim":null},"kind":"specification",
           "subject":{"component":"wheel_lug_nut","property":"torque"},"simulated":true},
          {"vehicle":{"make":"simmotors","model":"qzx","year_from":2020,"year_to":2022},"kind":"procedure",
           "subject":{"component":"brake_pad","operation":"replace","axle":"front"},"simulated":true},
          {"vehicle":{"make":"other","model":"m","year_from":2021,"year_to":2021},"kind":"specification",
           "subject":{"component":"oil"},"simulated":false}]}
        """#))
        check(coverage.byVehicle.count == 2 && coverage.byVehicle[0].items.count == 2, "grouped per vehicle in order")
        check(coverage.byVehicle[0].vehicle.title == "2020–2022 simmotors qzx", "vehicle title with a year range")
        check(coverage.byVehicle[1].vehicle.title == "2021 other m", "single year")
        check(coverage.items[0].subject.title == "wheel lug nut torque", "subject words")
        check(coverage.items[1].subject.title == "front brake pad replace", "subject with axle")
        check(coverage.anySimulated, "simulated surfaces")

        // Supabase requests: never create users, publishable key only, refresh early.
        let now0 = Date(timeIntervalSince1970: 2_000_000)
        let auth = SupabaseAuth(projectURL: URL(string: "https://example.supabase.co")!, publishableKey: "pk")
        let otp = auth.requestCode(email: "a@b.co")
        let otpBody = try! JSONSerialization.jsonObject(with: otp.httpBody!) as! [String: Any]
        check(otp.url?.absoluteString == "https://example.supabase.co/auth/v1/otp", "otp URL")
        check(otpBody["create_user"] as? Bool == false, "sign-ups stay off")
        check(otp.value(forHTTPHeaderField: "apikey") == "pk" && otp.value(forHTTPHeaderField: "Authorization") == nil,
              "publishable key, no bearer")
        check(auth.refresh("r").url?.absoluteString == "https://example.supabase.co/auth/v1/token?grant_type=refresh_token",
              "refresh URL")
        let apple = try! JSONSerialization.jsonObject(with: auth.appleSignIn(idToken: "t", rawNonce: "n").httpBody!) as! [String: Any]
        check(apple["provider"] as? String == "apple" && apple["nonce"] as? String == "n", "apple sends the raw nonce")
        check(auth.signOut(accessToken: "a").value(forHTTPHeaderField: "Authorization") == "Bearer a", "logout bearer")

        // Sign-in link (PKCE): the challenge goes out, the verifier only in the exchange, back to the app only.
        let linkOTP = auth.requestCode(email: "a@b.co", codeChallenge: "ch")
        let linkBody = try! JSONSerialization.jsonObject(with: linkOTP.httpBody!) as! [String: Any]
        check(linkOTP.url?.absoluteString == "https://example.supabase.co/auth/v1/otp?redirect_to=carvis%3A%2F%2Fauth-callback",
              "link returns to the app")
        check(linkBody["code_challenge"] as? String == "ch" && linkBody["code_challenge_method"] as? String == "s256"
              && linkBody["create_user"] as? Bool == false && linkBody["code_verifier"] == nil, "challenge only, no sign-ups")
        check(otpBody["code_challenge"] == nil, "plain code request has no challenge")
        let exchange = auth.exchange(authCode: "c", codeVerifier: "v")
        let exchangeBody = try! JSONSerialization.jsonObject(with: exchange.httpBody!) as! [String: Any]
        check(exchange.url?.absoluteString == "https://example.supabase.co/auth/v1/token?grant_type=pkce"
              && exchangeBody["auth_code"] as? String == "c" && exchangeBody["code_verifier"] as? String == "v"
              && exchange.value(forHTTPHeaderField: "apikey") == "pk", "pkce exchange")
        // SHA-256 of a sample verifier (computed independently with Python hashlib), base64url without padding.
        let rfcDigest = Data([0x34, 0xfb, 0x18, 0xcd, 0xac, 0x12, 0xfb, 0xff, 0xf0, 0xaa, 0x4e, 0xbb, 0x5f, 0xd8, 0x32, 0x6f,
                              0x87, 0x6b, 0xdc, 0x90, 0x68, 0xde, 0x19, 0xe5, 0x12, 0x2e, 0x4c, 0x37, 0x20, 0xf9, 0x8d, 0x7d])
        check(SupabaseAuth.base64URL(rfcDigest) == "NPsYzawS-__wqk67X9gyb4dr3JBo3hnlEi5MNyD5jX0", "base64url, no padding")
        check(SupabaseAuth.base64URL(Data([0xfb, 0xff])) == "-_8", "url-safe alphabet")
        #if canImport(CryptoKit)
        check(SupabaseAuth.codeChallenge(for: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r-wW1gFWFOEjXk")
              == "NPsYzawS-__wqk67X9gyb4dr3JBo3hnlEi5MNyD5jX0", "S256 challenge")
        #endif
        func link(_ text: String) -> SupabaseAuth.LinkResult? { SupabaseAuth.linkResult(URL(string: text)!) }
        check(link("carvis://auth-callback?code=1b2c-3D_4") == .code("1b2c-3D_4"), "link code")
        check(link("CARVIS://Auth-Callback/?code=abc") == .code("abc"), "scheme and host are case-insensitive")
        check(link("carvis://auth-callback?error=access_denied&error_code=otp_expired") == .failed, "issuer error")
        check(link("carvis://auth-callback#error=access_denied&error_code=otp_expired&error_description=x") == .failed,
              "issuer error in the fragment")
        check(link("carvis://auth-callback?code=abc#error_code=otp_expired") == .failed, "an error wins over a code")
        for bad in ["carvis://auth-callback", "carvis://auth-callback?code=", "carvis://auth-callback?code=a&code=b",
                    "carvis://auth-callback?code=a%20b", "carvis://auth-callback?code=" + String(repeating: "a", count: 257)] {
            check(link(bad) == .failed, "unusable link \(bad)")
        }
        for other in ["carvis://glasses?x=1", "carvis://auth-callback/extra?code=a", "https://auth-callback?code=a",
                      "fb123://auth-callback?code=a", "carvis://evil.example?code=a"] {
            check(link(other) == nil, "not a sign-in link \(other)")
        }
        let pending = SupabaseAuth.PendingLink(email: "a@b.co", codeVerifier: "v", sentAt: now0)
        check(pending.isUsable(now: now0.addingTimeInterval(3599)), "link usable within the hour")
        check(!pending.isUsable(now: now0.addingTimeInterval(3600)), "link expires after an hour")
        check(!pending.isUsable(now: now0.addingTimeInterval(-1)), "a clock moved back does not extend it")

        let now = Date(timeIntervalSince1970: 1_000_000)
        let tokens = try! SupabaseAuth.tokens(status: 200, body: data(#"{"access_token":"a","refresh_token":"r","expires_in":3600,"user":{}}"#), now: now)
        check(tokens.expiresAt == now.addingTimeInterval(3600), "expiry from expires_in")
        check(!tokens.needsRefresh(now: now) && tokens.needsRefresh(now: now.addingTimeInterval(3541)), "refresh a minute early")
        func failure(_ status: Int, _ body: String) -> SupabaseAuth.Failure? {
            do { _ = try SupabaseAuth.tokens(status: status, body: data(body), now: now); return nil }
            catch { return error as? SupabaseAuth.Failure }
        }
        check(failure(400, "{}") == .rejected, "400 rejected")
        check(failure(403, "{}") == .rejected, "403 rejected (expired code)")
        check(failure(429, "{}") == .rateLimited, "429")
        check(failure(502, "{}") == .unavailable, "5xx")
        check(failure(200, #"{"access_token":"","refresh_token":"r","expires_in":1}"#) == .malformed, "empty token")
        check(failure(200, #"{"access_token":"a","refresh_token":"r","expires_in":0}"#) == .malformed, "zero expiry")

        check(SupabaseAuth.isPlausibleEmail(" sam@shop.example "), "trimmed email")
        for bad in ["", "sam", "sam@", "@shop.com", "sam@shop", "sam@.com", "sam@shop.", "s am@shop.com", "a@b@c.com"] {
            check(!SupabaseAuth.isPlausibleEmail(bad), "bad email \(bad)")
        }
        check(SupabaseAuth.normalizedCode("123 456") == "123456", "spaces dropped")
        check(SupabaseAuth.normalizedCode("12345678") == "12345678", "8 digits")
        for bad in ["12345", "123456789", "12345a", "١٢٣٤٥٦"] {
            check(SupabaseAuth.normalizedCode(bad) == nil, "bad code \(bad)")
        }

        // The sign-in flow: only meaningful transitions; failures keep the user where they can act.
        var phase = SignInPhase.restoring
        check(phase.next(.restored(hasSession: true)) == .loadingAccount, "restore with a session loads the account")
        phase = phase.next(.restored(hasSession: false))
        check(phase == .signedOut(message: nil), "restore without a session")
        check(phase.next(.verified) == phase, "verified out of order is ignored")
        check(phase.next(.accountLoaded) == phase, "no jump to signed in")
        phase = phase.next(.sendCode(email: "a@b.co"))
        check(phase == .sendingCode(email: "a@b.co") && phase.isBusy, "sending")
        check(phase.next(.codeFailed(.rejected)) == .signedOut(message: SignInPhase.text(for: .rejected, sending: true)),
              "unknown address is said plainly")
        phase = phase.next(.codeSent)
        check(phase == .awaitingCode(email: "a@b.co", message: nil), "awaiting code")
        check(phase.next(.changeEmail) == .signedOut(message: nil), "change email")
        check(phase.next(.sendCode(email: "a@b.co")) == .sendingCode(email: "a@b.co"), "resend")
        phase = phase.next(.submit(code: "123456"))
        check(phase == .verifying(email: "a@b.co"), "verifying")
        check(phase.next(.verifyFailed(.rejected))
              == .awaitingCode(email: "a@b.co", message: SignInPhase.text(for: .rejected, sending: false)),
              "a wrong code stays on code entry")
        phase = phase.next(.verified)
        check(phase == .loadingAccount, "verified loads the account")
        check(phase.next(.accountFailed(.transport)) == .signedOut(message: SignInPhase.text(for: .transport)), "offline")
        check(phase.next(.accountFailed(.unsupportedClient)) == .signedOut(message: SignInPhase.text(for: .unsupportedClient)),
              "old app")
        phase = phase.next(.accountLoaded)
        check(phase == .signedIn && !phase.isBusy, "signed in")
        check(phase.next(.signOut) == .signedOut(message: nil), "sign out from anywhere")
        check(phase.next(.sendCode(email: "x@y.co")) == .signedIn, "signed in ignores a stray send")
        check(phase.next(.linkOpened(email: "x@y.co")) == .signedIn && phase.next(.linkFailed) == .signedIn,
              "a link never replaces a session")

        // The emailed link: from the code screen, or after the app was closed (signed out).
        let failedLink = SignInPhase.linkFailedText
        check(SignInPhase.signedOut(message: nil).next(.linkOpened(email: "a@b.co")) == .verifying(email: "a@b.co"),
              "link after relaunch")
        check(SignInPhase.awaitingCode(email: "a@b.co", message: "old").next(.linkOpened(email: "a@b.co"))
              == .verifying(email: "a@b.co"), "link from the code screen")
        check(SignInPhase.signedOut(message: nil).next(.linkFailed) == .signedOut(message: failedLink), "dead link, signed out")
        check(SignInPhase.awaitingCode(email: "a@b.co", message: nil).next(.linkFailed)
              == .awaitingCode(email: "a@b.co", message: failedLink), "dead link, code screen")
        check(SignInPhase.verifying(email: "a@b.co").next(.linkFailed) == .awaitingCode(email: "a@b.co", message: failedLink),
              "rejected exchange never leaves the screen busy")
        for busy in [SignInPhase.restoring, .sendingCode(email: "a@b.co"), .loadingAccount] {
            check(busy.next(.linkOpened(email: "x@y.co")) == busy && busy.next(.linkFailed) == busy, "busy ignores links \(busy)")
        }

        // The client: headers, path rules, one 401 retry for repeatable requests only.
        let tokenSource = FakeTokens()
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        var client = V1Client(baseURL: URL(string: "https://api.example")!, tokens: tokenSource, clientVersion: "1.0.0")
        client.session = URLSession(configuration: configuration)

        let request = try! client.makeRequest(.post, "/v1/vehicles", query: [URLQueryItem(name: "limit", value: "5")],
                                              body: ["vin": "x"], workspace: "w2", idempotencyKey: "k", token: "t",
                                              timeout: 5)
        check(request.url?.absoluteString == "https://api.example/v1/vehicles?limit=5", "URL and query")
        check(request.value(forHTTPHeaderField: "Authorization") == "Bearer t", "bearer")
        check(request.value(forHTTPHeaderField: "X-Client-Version") == "1.0.0", "client version")
        check(request.value(forHTTPHeaderField: "X-Workspace-Id") == "w2", "workspace header")
        check(request.value(forHTTPHeaderField: "Idempotency-Key") == "k", "idempotency key")
        check(request.value(forHTTPHeaderField: "Content-Type") == "application/json", "json body")
        for bad in ["/vision-query", "/v1/../upload", "v1/me"] {
            check((try? client.makeRequest(.get, bad, body: nil, workspace: nil, idempotencyKey: nil, token: "t",
                                           timeout: 5)) == nil, "only /v1 paths: \(bad)")
        }

        StubProtocol.script = [401, 200]
        let me2: V1.Me? = try? await client.send(.get, "/v1/me")
        check(me2?.id == "u", "GET retried once after a 401")
        check(await tokenSource.forced == 1 && StubProtocol.seen == ["Bearer t0", "Bearer t1"], "with a refreshed token")

        StubProtocol.reset([401, 200])
        do {
            try await client.sendEmpty(.post, "/v1/calls", body: ["vehicle_id": "v"])
            check(false, "a non-idempotent POST is never repeated")
        } catch {
            check(error as? V1.Failure == .unauthorized && StubProtocol.seen.count == 1, "POST without a key: one attempt")
        }

        StubProtocol.reset([401, 200])
        let keyed: V1.Me? = try? await client.send(.post, "/v1/feedback", body: ["x": "y"], idempotencyKey: "k")
        check(keyed?.id == "u" && StubProtocol.seen.count == 2, "POST with an Idempotency-Key is retried")

        StubProtocol.reset([401, 401, 200])
        do {
            let _: V1.Me = try await client.send(.get, "/v1/me")
            check(false, "a second 401 ends the session")
        } catch {
            check(error as? V1.Failure == .unauthorized && StubProtocol.seen.count == 2, "at most one retry")
        }

        StubProtocol.reset([200], body: "{\"unexpected\":true}")
        do {
            let _: V1.Me = try await client.send(.get, "/v1/me")
            check(false, "contract mismatch")
        } catch {
            check(error as? V1.Failure == .malformedResponse, "a 2xx that breaks the contract is malformed")
        }

        print("V1 contract, sign-in and client checks passed: \(checks)")
    }
}

actor FakeTokens: AccessTokenProvider {
    var forced = 0
    func accessToken(forceRefresh: Bool) async throws -> String {
        if forceRefresh { forced += 1 }
        return "t\(forced)"
    }
}

/// Answers each request with the next scripted status and records the Authorization header.
final class StubProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var script: [Int] = []
    nonisolated(unsafe) static var seen: [String] = []
    nonisolated(unsafe) static var body = #"{"id":"u","email":"a@b.co","display_name":null}"#

    static func reset(_ statuses: [Int], body: String = #"{"id":"u","email":"a@b.co","display_name":null}"#) {
        script = statuses
        seen = []
        self.body = body
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.seen.append(request.value(forHTTPHeaderField: "Authorization") ?? "")
        let status = Self.script.isEmpty ? 500 : Self.script.removeFirst()
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data((status == 200 ? Self.body : "{}").utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
