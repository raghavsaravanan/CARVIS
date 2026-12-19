import Foundation

// Small contract stand-ins let the controller run on macOS without Vapi, Meta, or AVAudioSession.
struct Vehicle: Equatable, Sendable { let model: String }
struct ConversationHandle: Equatable, Sendable { let sessionID: String; let deviceToken: String }
struct ConversationCall: Sendable { let generation: Int; let variableValues: [String: String]; var binding: CallBinding? = nil }
struct ConversationState: Sendable { let summary: String }
struct ConversationAPIError: LocalizedError { let status: Int; var errorDescription: String? { "server error" } }

@MainActor
final class FakeProvider: VoiceCallProvider {
    var onConnected: (() -> Void)?
    var onEnded: ((String?) -> Void)?
    var startError: Error?
    var connectBeforeFailure = false
    var holdStart = false
    var continuation: CheckedContinuation<String, Error>?
    var ends = 0
    var starts = 0
    var mutes: [Bool] = []
    var delivered: [String] = []
    var metadata: [String: Any] = [:]
    var overrides: [String: Any] = [:]

    func start(metadata: [String: Any], overrides: [String: Any]) async throws -> String {
        starts += 1
        self.metadata = metadata
        self.overrides = overrides
        if connectBeforeFailure { onConnected?() }
        if let startError { throw startError }
        if holdStart { return try await withCheckedThrowingContinuation { continuation = $0 } }
        return "vapi-call"
    }
    func end() { ends += 1 }
    func setMicrophoneMuted(_ muted: Bool) async { mutes.append(muted) }
    func deliver(question: String) { delivered.append(question) }
}

@MainActor
final class FakeRoute: VoiceAudioRoute {
    var current: VoiceRouteStatus = .ready
    var acquireError: Error?
    var holdAcquire = false
    var acquireContinuation: CheckedContinuation<Void, Error>?
    var acquired = 0
    var released = 0
    var preferred = 0
    var observer: (@MainActor () -> Void)?
    func acquire() async throws {
        acquired += 1
        if let acquireError { throw acquireError }
        if holdAcquire { try await withCheckedThrowingContinuation { acquireContinuation = $0 } }
    }
    func status() -> VoiceRouteStatus { current }
    func prefer() async { preferred += 1 }
    func observeChanges(_ action: @escaping @MainActor () -> Void) { observer = action }
    func release() async { released += 1 }
    func change(_ status: VoiceRouteStatus) { current = status; observer?() }
}

actor FakeBackend: VoiceSessionBackend {
    var createError: Error?
    var bindError: Error?
    var createCount = 0
    var updated: [Vehicle] = []
    var started: [String?] = []
    var bindings: [String] = []
    var ended: [Int] = []
    func setCreateError(_ error: Error) { createError = error }
    func setBindError(_ error: Error) { bindError = error }
    func createSession(ownerName: String, vehicle: Vehicle) async throws -> ConversationHandle {
        createCount += 1
        if let createError { throw createError }
        return ConversationHandle(sessionID: "session-\(createCount)", deviceToken: "token")
    }
    func updateVehicle(_ handle: ConversationHandle, vehicle: Vehicle) async throws { updated.append(vehicle) }
    func startCall(_ handle: ConversationHandle, openingQuestion: String?) async throws -> ConversationCall {
        started.append(openingQuestion)
        return ConversationCall(generation: started.count, variableValues: ["vehicle": "server verified"])
    }
    func bindCall(_ handle: ConversationHandle, call: ConversationCall, vapiCallID: String) async throws {
        if let bindError { throw bindError }
        bindings.append(vapiCallID)
    }
    func endCall(_ handle: ConversationHandle, call: ConversationCall, reason: String) async throws { ended.append(call.generation) }
    func state(_ handle: ConversationHandle) async throws -> ConversationState { ConversationState(summary: "server") }
}

/// The `/v1` backend (M4-6b) as the controller sees it: a start that carries a call ID and a nonce, held or failed on
/// demand, a bind and an end by call ID. Errors are the app's own `V1VoiceError` (V1Calls.swift).
actor FakeV1Backend: VoiceSessionBackend {
    static let nonce = "n0nce-secret-value-0000000000000000000000000"
    var startError: Error?
    var bindError: Error?
    var holdStart = false
    var holdBind = false
    var startContinuation: CheckedContinuation<Void, Never>?
    var bindContinuation: CheckedContinuation<Void, Never>?
    var startCount = 0
    var bindings: [(callID: String, nonce: String, vapiCallID: String)] = []
    var bindAttempts = 0
    var ended: [String] = []
    func configure(startError: Error? = nil, bindError: Error? = nil, holdStart: Bool = false, holdBind: Bool = false) {
        self.startError = startError
        self.bindError = bindError
        self.holdStart = holdStart
        self.holdBind = holdBind
    }
    var startHeld: Bool { startContinuation != nil }
    var bindHeld: Bool { bindContinuation != nil }
    func releaseStart() { startContinuation?.resume(); startContinuation = nil }
    func releaseBind() { bindContinuation?.resume(); bindContinuation = nil }
    func createSession(ownerName: String, vehicle: Vehicle) async throws -> ConversationHandle {
        ConversationHandle(sessionID: "conv-1", deviceToken: "")
    }
    func updateVehicle(_ handle: ConversationHandle, vehicle: Vehicle) async throws {}
    func startCall(_ handle: ConversationHandle, openingQuestion: String?) async throws -> ConversationCall {
        startCount += 1
        if holdStart { await withCheckedContinuation { startContinuation = $0 } }
        if let startError { throw startError }
        let id = "call-\(startCount)"
        return ConversationCall(generation: startCount, variableValues: ["carvis_call_id": id, "bind_nonce": Self.nonce],
                                binding: CallBinding(callID: id, nonce: Self.nonce))
    }
    func bindCall(_ handle: ConversationHandle, call: ConversationCall, vapiCallID: String) async throws {
        bindAttempts += 1
        if holdBind { await withCheckedContinuation { bindContinuation = $0 } }
        if let bindError { throw bindError }
        bindings.append((call.binding!.callID, call.binding!.nonce, vapiCallID))
    }
    func endCall(_ handle: ConversationHandle, call: ConversationCall, reason: String) async throws {
        ended.append(call.binding!.callID)
    }
    func state(_ handle: ConversationHandle) async throws -> ConversationState { throw V1.Failure.notFound }
}

@main
@MainActor
struct VoiceSessionControllerTests {
    static var checks = 0
    static func check(_ value: Bool, _ label: String) {
        precondition(value, label)
        checks += 1
    }
    static func until(_ condition: @escaping @MainActor () async -> Bool) async {
        for _ in 0..<1000 {
            if await condition() { return }
            await Task.yield()
        }
        preconditionFailure("timed out waiting for test state")
    }
    static func main() async {
        let vehicle = Vehicle(model: "WRX")

        // Session warmup, call start/bind, route loss/recovery, termination, and duplicate end.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            var calls: [(String, Int)] = []
            controller.onEvent = { events.append($0) }
            controller.onCallStarted = { calls.append(($0.sessionID, $1)) }
            controller.activate(backend: backend, ownerName: "Technician", vehicle: vehicle)
            await until { await backend.createCount == 1 }
            controller.start(backend: backend, ownerName: "Technician", vehicle: vehicle, openingQuestion: "where is it")
            await until { calls.count == 1 }
            check(await backend.createCount == 1, "warm session reused")
            check(provider.metadata["carvis_session_id"] as? String == "session-1", "session passed to Vapi")
            check(provider.overrides["firstMessageMode"] as? String == "assistant-waits-for-user", "opening turn waits")
            check(await backend.bindings == ["vapi-call"], "call bound to generation")
            provider.onConnected?()
            controller.verifyRoute()
            await until { events.contains(.routeReady) }
            route.change(.unavailable("disconnected"))
            check(events.contains(.routeLost("disconnected")), "disconnect pauses route")
            route.change(.ready)
            check(events.filter { $0 == .routeReady }.count == 2, "reconnect restores route")
            controller.deliver(question: "where is it")
            check(provider.delivered == ["where is it"], "question delivered once")
            let staleEnd = provider.onEnded
            controller.end()
            provider.onEnded?(nil)
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended == [1] && route.released == 1, "server generation and audio released once")
            staleEnd?("late")
            check(events.filter { if case .ended = $0 { return true }; return false }.count == 1, "stale callback ignored")
            check(calls.count == 1 && calls[0].0 == "session-1" && calls[0].1 == 1, "one call opened")
        }

        // A failed session cannot start a provider or acquire an audio route.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            await backend.setCreateError(ConversationAPIError(status: 503))
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { events.contains { if case .startFailed = $0 { return true }; return false } }
            check(route.acquired == 0 && provider.metadata.isEmpty, "session failure stops before audio and Vapi")
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(route.released == 1, "failure releases route")
        }

        // Vapi initialization failure closes the server generation and releases the route.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            provider.startError = ConversationAPIError(status: 500)
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { events.contains { if case .startFailed = $0 { return true }; return false } }
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended == [1] && route.released == 1, "provider failure cleans up")
        }

        // A provider that connects then fails still delivers an end event for shutdown.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            provider.connectBeforeFailure = true
            provider.startError = ConversationAPIError(status: 500)
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { events.contains { if case .ended = $0 { return true }; return false } }
            check(events.contains(.connected), "early provider connection observed")
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended == [1], "connected startup failure closes generation")
        }

        // Audio acquisition failure also closes any server generation that already opened.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            route.acquireError = ConversationSetupError.message("glasses route unavailable")
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { events.contains { if case .startFailed = $0 { return true }; return false } }
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended == [1], "failed route closes server generation")
            check(route.released == 1 && provider.metadata.isEmpty, "failed route never starts Vapi")
        }

        // A Vapi call without a server binding cannot continue taking voice turns.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            await backend.setBindError(ConversationAPIError(status: 503))
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { events.contains { if case .startFailed = $0 { return true }; return false } }
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(provider.starts == 1 && provider.ends >= 1, "unbound Vapi call stopped")
            check(await backend.ended == [1] && route.released == 1, "bind failure closes server generation and audio")
        }

        // Ending while provider.start is suspended cannot revive or bind a stale call.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            provider.holdStart = true
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { provider.continuation != nil }
            let staleConnect = provider.onConnected
            controller.end()
            controller.shutdown()
            provider.continuation?.resume(returning: "too-late")
            await until { events.contains(.shutdownComplete) }
            staleConnect?()
            check(!events.contains(.connected), "late connection ignored")
            check(await backend.bindings.isEmpty && route.released == 1, "cancelled call never bound and audio released")
            check(provider.ends >= 1, "late provider stopped")
        }

        // Cancellation during route acquisition still ends the server call after it opens.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            route.holdAcquire = true
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { route.acquireContinuation != nil }
            controller.end()
            controller.shutdown()
            route.acquireContinuation?.resume()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended == [1], "cancelled route still closes generation")
            check(route.released == 1 && provider.metadata.isEmpty, "cancelled route releases audio without Vapi")
        }

        // The confirmed vehicle context is updated before the next call.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            let controller = VoiceSessionController(provider: provider, route: route)
            var calls = 0
            controller.onCallStarted = { _, _ in calls += 1 }
            controller.activate(backend: backend, ownerName: "", vehicle: vehicle)
            await until { await backend.createCount == 1 }
            controller.start(backend: backend, ownerName: "", vehicle: Vehicle(model: "Civic"), openingQuestion: nil)
            await until { calls == 1 }
            check(await backend.updated == [Vehicle(model: "Civic")], "vehicle update precedes call")
            controller.shutdown()
        }

        // Reactivation during a previous call's shutdown waits for release and starts fresh.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeBackend()
            let controller = VoiceSessionController(provider: provider, route: route)
            var calls = 0
            var shutdowns = 0
            controller.onCallStarted = { _, _ in calls += 1 }
            controller.onEvent = { if $0 == .shutdownComplete { shutdowns += 1 } }
            controller.activate(backend: backend, ownerName: "", vehicle: vehicle)
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { calls == 1 }
            controller.activate(backend: backend, ownerName: "", vehicle: Vehicle(model: "Civic"))
            controller.shutdown()
            await until { let count = await backend.createCount; return shutdowns == 1 && count == 2 }
            check(route.released == 1, "old audio released before next session")
            check(await backend.createCount == 2, "new activation makes a new session")
        }

        // Phone/glasses route selection is exclusive, and rapid starts create one generation.
        do {
            let provider = FakeProvider(), glassesRoute = FakeRoute(), phoneRoute = FakeRoute()
            let backend = FakeBackend()
            let controller = VoiceSessionController(provider: provider, route: glassesRoute)
            var calls = 0
            var events: [VoiceSessionEvent] = []
            controller.onCallStarted = { _, _ in calls += 1 }
            controller.onEvent = { events.append($0) }
            check(controller.selectRoute(phoneRoute), "phone route selected before call")
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { calls == 1 }
            let generationCount = await backend.started.count
            check(provider.starts == 1 && generationCount == 1, "rapid taps create one call")
            check(phoneRoute.acquired == 1 && glassesRoute.acquired == 0, "phone route owns audio")
            check(!controller.selectRoute(glassesRoute), "route cannot switch during call")
            provider.onEnded?(nil)
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(phoneRoute.released == 1, "phone route released before switch")
            check(controller.selectRoute(glassesRoute), "glasses route restored between calls")
            controller.activate(backend: backend, ownerName: "", vehicle: vehicle)
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { calls == 2 }
            check(glassesRoute.acquired == 1, "glasses path can start again")
            controller.shutdown()
        }
        await v1Checks(vehicle: vehicle)
        print("\(checks) voice session controller checks passed")
    }

    /// Lets queued main-actor work run, to check that something did not happen.
    static func settle() async {
        for _ in 0..<200 { await Task.yield() }
    }

    static func startFailures(_ events: [VoiceSessionEvent]) -> [String] {
        events.compactMap { if case .startFailed(let reason) = $0 { return reason } else { return nil } }
    }

    /// M4-6b: the controller over the `/v1` backend fake.
    static func v1Checks(vehicle: Vehicle) async {
        // Start once, Vapi gets exactly the server's variables, the bind waits for Vapi to connect, then connected.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeV1Backend()
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            var calls: [(String, Int)] = []
            controller.onEvent = { events.append($0) }
            controller.onCallStarted = { calls.append(($0.sessionID, $1)) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: "torque?")
            await until { provider.starts == 1 }
            check(provider.metadata.isEmpty, "v1: no metadata to Vapi")
            check(Set(provider.overrides.keys) == ["variableValues"], "v1: variableValues and nothing else")
            check(provider.overrides["variableValues"] as? [String: String]
                  == ["carvis_call_id": "call-1", "bind_nonce": FakeV1Backend.nonce], "v1: exactly the server's variables")
            await settle()
            check(await backend.bindAttempts == 0, "v1: no bind before Vapi connects")
            check(!events.contains(.connected) && calls.isEmpty, "v1: not connected before the bind")
            provider.onConnected?()
            await until { calls.count == 1 }
            let bound = await backend.bindings
            check(bound.count == 1 && bound[0].callID == "call-1" && bound[0].nonce == FakeV1Backend.nonce
                  && bound[0].vapiCallID == "vapi-call", "v1: bind {vapi_call_id, bind_nonce} of this call")
            check(events.filter { $0 == .connected }.count == 1, "v1: connected reported once, after the bind")
            check(await backend.startCount == 1, "v1: one start")
            provider.onEnded?(nil)
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended == ["call-1"] && route.released == 1, "v1: end by call ID, audio released")
        }

        // 503 (ingress_not_v2 until B5e): voice unavailable, Vapi never started, the start never retried.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeV1Backend()
            await backend.configure(startError: V1VoiceError.call(.unavailable(code: "ingress_not_v2", retryable: true)))
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { !startFailures(events).isEmpty }
            check(startFailures(events) == [V1VoiceError.unavailableMessage], "v1: 503 shows voice unavailable")
            await settle()
            check(await backend.startCount == 1 && provider.starts == 0, "v1: no automatic retry, no Vapi")
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(await backend.ended.isEmpty && route.released == 1, "v1: nothing to end, audio released")
            check(await backend.startCount == 1, "v1: still one start after shutdown")
        }

        // End while the start request is pending: the late reply is ended on the server and never resurrects the call.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeV1Backend()
            await backend.configure(holdStart: true)
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            var calls = 0
            controller.onEvent = { events.append($0) }
            controller.onCallStarted = { _, _ in calls += 1 }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { await backend.startHeld }
            controller.end()
            check(events.contains(.ended(nil)), "v1: End during start ends at once")
            controller.shutdown()
            await backend.releaseStart()
            await until { events.contains(.shutdownComplete) }
            check(provider.starts == 0 && calls == 0 && !events.contains(.connected), "v1: late start reply ignored")
            check(await backend.ended == ["call-1"] && route.released == 1, "v1: the late call is ended, audio released")
            let (binds, starts) = (await backend.bindAttempts, await backend.startCount)
            check(binds == 0 && starts == 1, "v1: no bind, no second start")
        }

        // End while waiting for Vapi to connect: no bind; a late connection is ignored.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeV1Backend()
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { provider.starts == 1 }
            let lateConnect = provider.onConnected
            controller.end()
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            lateConnect?()
            await settle()
            check(await backend.bindAttempts == 0 && !events.contains(.connected), "v1: End before connect never binds")
            check(await backend.ended == ["call-1"] && provider.ends >= 1, "v1: ended on the server and on Vapi")
        }

        // End while the bind is pending: a late bind success does not resurrect the call.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeV1Backend()
            await backend.configure(holdBind: true)
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            var calls = 0
            controller.onEvent = { events.append($0) }
            controller.onCallStarted = { _, _ in calls += 1 }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { provider.starts == 1 }
            provider.onConnected?()
            await until { await backend.bindHeld }
            controller.end()
            controller.shutdown()
            await backend.releaseBind()
            await until { events.contains(.shutdownComplete) }
            check(!events.contains(.connected) && calls == 0, "v1: late bind reply ignored")
            check(await backend.ended == ["call-1"] && route.released == 1, "v1: call ended after a late bind")
            check(await backend.bindAttempts == 1, "v1: bind sent once")
        }

        // A bind refusal ends the Vapi call with visible copy and is not retried.
        do {
            let provider = FakeProvider(), route = FakeRoute(), backend = FakeV1Backend()
            let stale = V1VoiceError.call(.conflict(code: "stale_generation", details: [:]))
            await backend.configure(bindError: stale)
            let controller = VoiceSessionController(provider: provider, route: route)
            var events: [VoiceSessionEvent] = []
            controller.onEvent = { events.append($0) }
            controller.start(backend: backend, ownerName: "", vehicle: vehicle, openingQuestion: nil)
            await until { provider.starts == 1 }
            provider.onConnected?()
            await until { !startFailures(events).isEmpty }
            check(startFailures(events) == [stale.problem.message], "v1: stale generation shown")
            controller.shutdown()
            await until { events.contains(.shutdownComplete) }
            check(provider.ends >= 1 && !events.contains(.connected), "v1: unbound Vapi call stopped")
            let (binds, starts) = (await backend.bindAttempts, await backend.startCount)
            check(binds == 1 && starts == 1, "v1: no retried bind or start")
            check(await backend.ended == ["call-1"], "v1: server call ended")
        }

        // The nonce is never in a textual form of the binding.
        let binding = CallBinding(callID: "call-1", nonce: FakeV1Backend.nonce)
        var dumped = ""
        dump(binding, to: &dumped)
        for text in [String(describing: binding), String(reflecting: binding), dumped] {
            check(!text.contains(FakeV1Backend.nonce), "binding redacts the nonce")
        }
    }
}
