import SwiftUI

/// The access flow (Figma P01, P02, P02b, E01; roadmap 15, M4-3), designed as one continuous piece around the dial:
///
/// 1. **Launch.** The iOS launch screen is the white CARVIS mark on petrol; the app opens on the same mark, and the
///    dial grows out of it, breathing while the session is restored.
/// 2. **Sign-in.** The surface turns to paper and the dial glides up: email, then a 6–8 digit code that auto-advances,
///    takes paste and Mail's autofill, counts down to resend and says plainly what went wrong.
/// 3. **You're in.** About a second on petrol: the dial activates with the connected cue and a haptic, then hands off,
///    flying into the Call tab when the shell is next.
/// 4. **Workspace choice** and **coverage**, short, then the shell.
///
/// One dial instance lives above every step (`DialSlot` marks where it should be), so it never cuts: it moves,
/// resizes, changes tint and morphs state between steps. The auth logic is `SessionStore`'s, unchanged.
struct AccessFlowView: View {
    let store: SessionStore
    /// True while the flow holds the screen after the account is ready ("You're in" and its hand-off).
    @Binding var holding: Bool
    @State private var moment: Moment?
    @State private var momentStart = Date.distantPast
    @State private var momentCount = 0
    /// The address the code screen is for, so a resend stays on the code screen.
    @State private var codeEmail: String?
    @State private var signedOutNotice = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    enum Moment: Equatable { case youreIn, handoff }

    var body: some View {
        let stage = currentStage
        ZStack {
            (stage.onPetrol ? CarvisColor.petrol : CarvisColor.background)
                .ignoresSafeArea()
                .animation(.easeInOut(duration: Choreography.accessSurface), value: stage.onPetrol)
            content(stage)
                .environment(\.dialSlotOwner, stage.contentKey)
                .id(stage.contentKey)
                .transition(transition(for: stage))
        }
        .animation(reduceMotion ? .carvisFade : .carvisCard, value: stage.contentKey)
        .overlayPreferenceValue(DialSlotKey.self) { anchors in
            GeometryReader { proxy in
                // Only the arriving step's slot counts: a leaving step keeps reporting its own (moving) slot while its
                // transition runs, and following it made the dial dip into the next step's form.
                AccessDial(stage: stage, anchor: anchors[stage.contentKey], proxy: proxy, bloomStart: momentStart)
            }
            .ignoresSafeArea()
            .allowsHitTesting(false)
        }
        .tint(CarvisColor.text)
        .foregroundStyle(CarvisColor.text)
        .carvisPetrolSurface(stage.onPetrol)
        .sensoryFeedback(.success, trigger: momentCount)
        .onChange(of: store.phase) { old, new in phaseChanged(from: old, to: new) }
        .onAppear { MomentCues.prepare() }
    }

    // MARK: Stages

    enum Stage: Equatable {
        case launch, email, code, youreIn, handoff, workspaces, coverage, deletion

        var onPetrol: Bool { self == .launch || self == .youreIn }
        /// Content that keeps its identity across stages (the code screen through verifying and resend).
        var contentKey: String {
            switch self {
            case .handoff: "youreIn"
            default: "\(self)"
            }
        }
    }

    private var currentStage: Stage {
        #if DEBUG
        if LabBackend.screen == "launch" { return .launch }
        #endif
        if store.deletionStatus != nil { return .deletion }
        if let moment { return moment == .youreIn ? .youreIn : .handoff }
        switch store.phase {
        case .restoring, .loadingAccount:
            return .launch
        case .signedOut:
            return .email
        case .sendingCode(let email):
            return email == codeEmail ? .code : .email
        case .awaitingCode, .verifying:
            return .code
        case .signedIn:
            if store.needsWorkspaceChoice { return .workspaces }
            return store.needsCoverage ? .coverage : .handoff
        }
    }

    @ViewBuilder
    private func content(_ stage: Stage) -> some View {
        switch stage {
        case .launch:
            LaunchStage()
        case .email:
            EmailStage(store: store, signedOutNotice: signedOutNotice)
        case .code:
            CodeStage(store: store, email: codeEmail ?? "")
        case .youreIn, .handoff:
            YoureInStage(name: store.me.map { PersonName.display(name: $0.displayName, email: nil) }, leaving: stage == .handoff)
        case .workspaces:
            NavigationStack { WorkspacePickerView(store: store) }
        case .coverage:
            NavigationStack { CoverageDisclosureView(store: store) }
        case .deletion:
            DeletionStatusView(store: store)
        }
    }

    private func transition(for stage: Stage) -> AnyTransition {
        if reduceMotion { return .opacity }
        switch stage {
        case .code, .workspaces, .coverage: return .carvisPush()
        case .youreIn, .handoff: return .carvisText
        default: return .opacity
        }
    }

    // MARK: The "You're in" moment

    private func phaseChanged(from old: SignInPhase, to new: SignInPhase) {
        switch (old, new) {
        case (.sendingCode, .awaitingCode(let email, _)), (.signedOut, .awaitingCode(let email, _)),
             (.signedOut, .verifying(let email)):
            codeEmail = email
        case (.awaitingCode, .signedOut), (.sendingCode, .signedOut):
            codeEmail = nil
        default:
            break
        }
        if case .signedOut(nil) = new, old == .signedIn { signedOutNotice = true }
        if case .sendingCode = new { signedOutNotice = false }
        // Verified (code, link or Apple): the moment begins while the account loads.
        let verified: Bool = switch (old, new) {
        case (.verifying, .loadingAccount), (.verifying, .signedIn), (.signedOut, .loadingAccount): true
        default: false
        }
        if verified { beginMoment() }
        if case .signedOut = new, moment != nil {
            // The account could not be loaded: the sign-in screen says why.
            moment = nil
            holding = false
            codeEmail = nil
        }
    }

    private func beginMoment() {
        guard moment == nil else { return }
        holding = true
        momentStart = Date()
        moment = .youreIn
        momentCount += 1
        MomentCues.play(.connected)
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(reduceMotion ? 0.8 : Choreography.signedInHold))
            // The account may still be loading; the moment holds (the dial keeps listening) until it is.
            var waited = 0.0
            while store.phase == .loadingAccount && waited < 20 {
                try? await Task.sleep(for: .milliseconds(50))
                waited += 0.05
            }
            guard moment == .youreIn else { return }
            if store.isReady {
                moment = .handoff
                try? await Task.sleep(for: .seconds(reduceMotion ? 0.2 : 0.5))
            }
            moment = nil
            holding = false
        }
    }
}

// MARK: The one dial

/// Where the access flow's dial should be on this step: a clear frame that reports its bounds.
/// Keyed by the step that owns the slot, so the dial follows only the current step.
private struct DialSlotKey: PreferenceKey {
    static let defaultValue: [String: Anchor<CGRect>] = [:]
    static func reduce(value: inout [String: Anchor<CGRect>], nextValue: () -> [String: Anchor<CGRect>]) {
        value.merge(nextValue()) { _, new in new }
    }
}

private extension EnvironmentValues {
    /// The step a `DialSlot` belongs to (`Stage.contentKey`).
    @Entry var dialSlotOwner: String = ""
}

private struct DialSlot: View {
    let size: CGFloat
    @Environment(\.dialSlotOwner) private var owner

    var body: some View {
        Color.clear
            .frame(width: size, height: size)
            .anchorPreference(key: DialSlotKey.self, value: .bounds) { [owner: $0] }
            .accessibilityHidden(true)
    }
}

/// The dial drawn above every step at its slot. Without a slot it leaves (up and out on paper screens, into the Call
/// tab on the hand-off). It is one view throughout, so its pose, tint and springs carry across steps.
private struct AccessDial: View {
    let stage: AccessFlowView.Stage
    let anchor: Anchor<CGRect>?
    let proxy: GeometryProxy
    let bloomStart: Date
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let rect = target
        let size = CarvisMetrics.dial
        CarvisDial(state: state, tint: stage.onPetrol ? CarvisColor.onVoice : CarvisColor.petrol, size: size,
                   levelSource: stage == .youreIn ? bloom : nil, opensFrom: .ready)
            .frame(width: size, height: size)
            .scaleEffect(max(rect.width, 1) / size)
            .position(x: rect.midX, y: rect.midY)
            .opacity(visible ? 1 : 0)
            .animation(motion, value: rect)
            .animation(.easeOut(duration: 0.3), value: visible)
            .onChange(of: rect, initial: true) { _, new in if anchor != nil { lastRect = new } }
            .onChange(of: stage) { _, new in
                // A layout change inside one step (the keyboard) follows as quickly as the keyboard does.
                Task { @MainActor in
                    try? await Task.sleep(for: .seconds(0.7))
                    settledStage = new
                }
            }
    }

    @State private var settledStage: AccessFlowView.Stage?
    @State private var lastRect: CGRect?

    private var motion: Animation {
        if reduceMotion { return .carvisFade }
        return settledStage == stage ? .easeOut(duration: 0.28) : .carvisCard
    }

    private var visible: Bool { anchor != nil || (stage == .handoff && !reduceMotion) }

    private var state: DialState {
        switch stage {
        case .launch: .standby
        case .youreIn: .listening
        default: .ready
        }
    }

    private var target: CGRect {
        // The hand-off flies into the Home hero even while "You're in" is still leaving with its slot.
        if stage == .handoff && !reduceMotion { return DialFlight.homeHero(in: proxy.frame(in: .global)) }
        if let anchor { return proxy[anchor] }
        let width = proxy.size.width
        if stage == .handoff {
            // Into the Home hero, where the same Dial is waiting: the shell fades in under it (bold idea 1, the
            // sign-in leg). Reduce Motion fades in place instead.
            if reduceMotion { return lastRect ?? CGRect(x: width / 2 - 40, y: -120, width: 80, height: 80) }
            return DialFlight.homeHero(in: proxy.frame(in: .global))
        }
        return CGRect(x: width / 2 - 40, y: -120, width: 80, height: 80)
    }

    /// "You're in": the dial takes one breath in, as if it heard you.
    private var bloom: (Date) -> Double {
        let start = bloomStart
        return { date in
            let t = date.timeIntervalSince(start)
            guard t > 0.05 else { return 0 }
            if t < 0.3 { return 0.9 * (t - 0.05) / 0.25 }
            return max(0, 0.9 * exp(-(t - 0.3) * 3.2) + 0.06 * sin(t * 9) * exp(-(t - 0.3) * 2))
        }
    }
}

// MARK: 1 · Launch

/// The launch screen's mark, held while the session is restored: the dial sits exactly where the iOS launch screen
/// drew the mark, so the hand-over is invisible, and then it breathes. A word appears only if this takes a while.
private struct LaunchStage: View {
    @State private var slow = false

    var body: some View {
        ZStack {
            DialSlot(size: CarvisMetrics.dial * Choreography.launchMarkScale)
            Text("Opening CARVIS")
                .font(CarvisType.label)
                .foregroundStyle(CarvisColor.onVoice.opacity(0.7))
                .offset(y: CarvisMetrics.dial * 0.5 + 54)
                .opacity(slow ? 1 : 0)
                .animation(.easeOut(duration: 0.4), value: slow)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .ignoresSafeArea()
        .task {
            try? await Task.sleep(for: .seconds(1.6))
            slow = true
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Opening CARVIS")
    }
}

// MARK: 2 · Sign-in: email

/// Email first (Figma P01). Accounts are provisioned (the issuer never creates users here), so an unknown address is
/// told plainly to check it. Sign in with Apple appears only when the build enables it.
private struct EmailStage: View {
    let store: SessionStore
    var signedOutNotice = false
    @State private var email = ""
    @State private var shake = 0
    @FocusState private var focused: Bool
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        GeometryReader { geometry in
            let compact = geometry.size.height < 600
            Group {
                if typeSize.isAccessibilitySize {
                    ScrollView { column(dial: nil) }
                } else {
                    column(dial: compact ? 104 : 178)
                }
            }
            .frame(width: geometry.size.width, height: geometry.size.height)
        }
        .onChange(of: message) { _, new in if new != nil { shake += 1 } }
        .sensoryFeedback(.error, trigger: shake)
        #if DEBUG
        .task { await LabScreens.typeEmail(into: $email, focus: { focused = $0 }, send: send) }
        #endif
    }

    private func column(dial: CGFloat?) -> some View {
        VStack(spacing: 0) {
            if let dial {
                Spacer(minLength: 12)
                DialSlot(size: dial)
                Spacer(minLength: 20)
            }
            VStack(alignment: .leading, spacing: CarvisSpace.m) {
                Text("Expertise, within reach.")
                    .font(CarvisType.hero)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                if signedOutNotice {
                    CarvisStatusLine(text: "Signed out", tone: .positive)
                        .transition(.opacity)
                }
                if let message {
                    CarvisStatusLine(text: message, tone: .negative)
                        .transition(.opacity)
                }
                HStack(spacing: 10) {
                    Image(systemName: CarvisIcon.mail)
                        .font(.system(size: 17))
                        .foregroundStyle(CarvisColor.muted)
                        .accessibilityHidden(true)
                    TextField("Work email", text: $email)
                        .font(CarvisType.body)
                        .textContentType(.username)
                        .keyboardType(.emailAddress)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.continue)
                        .focused($focused)
                        .onSubmit(send)
                        .accessibilityIdentifier("carvisSignInEmail")
                }
                .carvisField(focused: focused)
                .modifier(Shake(trigger: shake))
                Button(action: send) {
                    if isSending {
                        HStack(spacing: 10) {
                            ProgressView().tint(CarvisColor.white)
                            Text("Sending")
                        }
                    } else {
                        Label("Continue", systemImage: CarvisIcon.forward)
                            .labelStyle(TrailingIconLabel())
                    }
                }
                .buttonStyle(.carvisPrimary)
                .disabled(!SupabaseAuth.isPlausibleEmail(email) || isSending)
                .accessibilityIdentifier("carvisSignInContinue")
                if store.canRetryAccount {
                    Button { Task { await store.retryAccount() } } label: {
                        Label("Try again", systemImage: CarvisIcon.retry)
                    }
                    .buttonStyle(.carvisSecondary)
                }
                if store.appleSignInEnabled {
                    AppleSignInButton(store: store)
                }
                Text("Accounts are set up by your shop.")
                    .font(CarvisType.caption)
                    .foregroundStyle(CarvisColor.muted)
                    .frame(maxWidth: .infinity)
                    .padding(.top, 2)
            }
            .animation(.carvisStatus, value: message)
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.bottom, 16)
        }
        .frame(maxWidth: 520)
        .frame(maxWidth: .infinity)
    }

    private var message: String? {
        if case .signedOut(let message?) = store.phase { return message }
        return nil
    }

    private var isSending: Bool { if case .sendingCode = store.phase { true } else { false } }

    private func send() {
        guard SupabaseAuth.isPlausibleEmail(email), !isSending else { return }
        // The keyboard stays up: the code step takes the focus at once, so the layout does not drop and rise again.
        Task { await store.sendCode(to: email) }
    }
}

// MARK: 2 · Sign-in: code

/// The code from the email (or the link in it, opened on this iPhone). Six boxes that fill as you type, grow to eight
/// for an 8-digit project, accept paste and Mail's one-time-code autofill, and send themselves when whole.
private struct CodeStage: View {
    let store: SessionStore
    let email: String
    @State private var code = ""
    @State private var shake = 0
    @State private var sentAt = Date()
    @State private var clipboardHasNumber = false
    @FocusState private var focused: Bool
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        GeometryReader { geometry in
            Group {
                if typeSize.isAccessibilitySize {
                    // Anchored to the bottom, so Paste and Resend sit just above the keyboard; the heading scrolls up.
                    ScrollView { column(dial: nil) }
                        .defaultScrollAnchor(.bottom)
                } else {
                    column(dial: geometry.size.height < 560 ? 84 : 132)
                }
            }
            .frame(width: geometry.size.width, height: geometry.size.height)
        }
        .onAppear { focused = true }
        .onChange(of: code) { old, new in codeChanged(from: old, to: new) }
        #if DEBUG
        .task { await LabScreens.typeCode(into: $code) }
        #endif
        .onChange(of: message) { _, new in
            guard new != nil else { return }
            shake += 1
            code = ""
            focused = true
        }
        .onChange(of: store.phase) { old, new in
            if case .sendingCode = old, case .awaitingCode = new { sentAt = Date() }
        }
        .sensoryFeedback(.error, trigger: shake)
    }

    private func column(dial: CGFloat?) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if let dial {
                HStack { Spacer(); DialSlot(size: dial); Spacer() }
                    .padding(.top, 12)
                    .padding(.bottom, 22)
            }
            VStack(alignment: .leading, spacing: CarvisSpace.m) {
                VStack(alignment: .leading, spacing: CarvisSpace.xs) {
                    Text("Check your email")
                        .font(CarvisType.display)
                        .accessibilityAddTraits(.isHeader)
                    let line = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 2))
                        : AnyLayout(HStackLayout(spacing: 6))
                    line {
                        Text(email)
                            .font(CarvisType.detail)
                            .foregroundStyle(CarvisColor.muted)
                            .lineLimit(typeSize.isAccessibilitySize ? 2 : 1)
                            .truncationMode(.middle)
                        Button("Change") {
                            code = ""
                            store.changeEmail()
                        }
                        .buttonStyle(.carvisQuiet)
                        .disabled(isBusy)
                    }
                }
                ZStack {
                    CodeBoxes(code: code, focused: focused, busy: isVerifying, failed: message != nil)
                        .modifier(Shake(trigger: shake))
                    TextField("", text: Binding(get: { code }, set: { code = SignInCode.sanitized($0) }))
                        .textContentType(.oneTimeCode)
                        .keyboardType(.numberPad)
                        .focused($focused)
                        .foregroundStyle(.clear)
                        .tint(.clear)
                        .opacity(0.02)
                        .disabled(isVerifying)
                        .accessibilityLabel("Sign-in code")
                        .accessibilityValue(code.isEmpty ? "Empty" : code.map(String.init).joined(separator: " "))
                        .accessibilityIdentifier("carvisSignInCode")
                }
                .frame(height: 60)
                .contentShape(Rectangle())
                .onTapGesture { focused = true }
                if let message {
                    CarvisStatusLine(text: message, tone: .negative)
                        .transition(.opacity)
                } else {
                    Text("Enter the code, or open the link on this iPhone.")
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.muted)
                }
                // Side by side; stacked at accessibility sizes, where both no longer fit inside the margins.
                let row = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: CarvisSpace.s))
                    : AnyLayout(HStackLayout(spacing: CarvisSpace.s))
                row {
                    // Paste shows only when the pasteboard holds a number (A4): pattern detection reads no contents,
                    // so no paste prompt appears until the user taps it.
                    if clipboardHasNumber {
                        PasteButton(payloadType: String.self) { strings in
                            guard let first = strings.first else { return }
                            code = SignInCode.sanitized(first)
                        }
                        .buttonBorderShape(.capsule)
                        .labelStyle(.titleAndIcon)
                        .tint(CarvisColor.surface2)
                        .foregroundStyle(CarvisColor.text)
                        .disabled(isBusy)
                        .transition(.opacity)
                    }
                    if !typeSize.isAccessibilitySize { Spacer(minLength: CarvisSpace.s) }
                    resend
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                }
            }
            .animation(.carvisStatus, value: message)
            .animation(.carvisStatus, value: clipboardHasNumber)
            .padding(.horizontal, CarvisMetrics.inset)
            Spacer(minLength: 12)
        }
        .frame(maxWidth: 520)
        .frame(maxWidth: .infinity)
        .task { await detectClipboardNumber() }
        .onReceive(NotificationCenter.default.publisher(for: UIPasteboard.changedNotification)) { _ in
            Task { await detectClipboardNumber() }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)) { _ in
            Task { await detectClipboardNumber() }
        }
    }

    private func detectClipboardNumber() async {
        let board = UIPasteboard.general
        guard board.hasStrings else { clipboardHasNumber = false; return }
        let found = (try? await board.detectedPatterns(for: [\.number])) ?? []
        clipboardHasNumber = !found.isEmpty
    }

    /// "Resend in 0:27", then "Send a new code".
    private var resend: some View {
        TimelineView(.periodic(from: .now, by: 1)) { timeline in
            let clock = ResendClock(sentAt: sentAt)
            let left = clock.remaining(now: timeline.date)
            Button {
                code = ""
                Task { await store.sendCode(to: email) }
            } label: {
                if isSending {
                    Text("Sending")
                } else if left > 0 {
                    HStack(spacing: 4) {
                        Text("Resend in")
                        Text(ResendClock.label(left))
                            .font(CarvisType.numeral(13, relativeTo: .footnote))
                            .contentTransition(.numericText(countsDown: true))
                            .animation(.carvisNumber, value: left)
                    }
                } else {
                    Label("Send a new code", systemImage: CarvisIcon.retry)
                }
            }
            .buttonStyle(.carvisQuiet)
            .disabled(left > 0 || isBusy)
        }
    }

    private var message: String? {
        if case .awaitingCode(_, let message?) = store.phase { return message }
        return nil
    }

    private var isVerifying: Bool { if case .verifying = store.phase { true } else { false } }
    private var isSending: Bool { if case .sendingCode = store.phase { true } else { false } }
    private var isBusy: Bool { isVerifying || isSending }

    private func codeChanged(from old: String, to new: String) {
        switch SignInCode.submit(old: old, new: new) {
        case .wait:
            return
        case .now:
            submit(new)
        case .afterPause:
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(SignInCode.pause))
                if code == new { submit(new) }
            }
        }
    }

    private func submit(_ value: String) {
        guard !isBusy, SupabaseAuth.normalizedCode(value) != nil else { return }
        Task { await store.verify(code: value) }
    }
}

/// The code's boxes: the next box is ringed in petrol with a blinking caret, digits pop in, the whole row shimmers
/// while the code is checked and turns red when it was wrong.
private struct CodeBoxes: View {
    let code: String
    let focused: Bool
    let busy: Bool
    let failed: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let count = SignInCode.boxes(for: code)
        let digits = Array(code)
        HStack(spacing: count > SignInCode.shortLength ? 6 : 9) {
            ForEach(0..<count, id: \.self) { index in
                let current = focused && !busy && index == min(digits.count, count - 1) && digits.count < count
                ZStack {
                    RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous)
                        .fill(CarvisColor.surface)
                    RoundedRectangle(cornerRadius: CarvisRadius.small, style: .continuous)
                        .strokeBorder(failed ? CarvisColor.red : (current ? CarvisColor.petrol : .clear), lineWidth: 1.5)
                    if index < digits.count {
                        Text(String(digits[index]))
                            .font(CarvisType.numeral(26))
                            .foregroundStyle(CarvisColor.text)
                            .transition(reduceMotion ? .opacity : .scale(scale: 0.6).combined(with: .opacity))
                    } else if current {
                        Caret()
                    }
                }
                .frame(maxWidth: 52)
                .frame(height: 58)
            }
        }
        .animation(.carvisStep, value: code)
        .animation(.carvisStatus, value: count)
        .carvisShimmer(busy)
        .accessibilityHidden(true)
    }
}

private struct Caret: View {
    @State private var on = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Capsule()
            .fill(CarvisColor.petrol)
            .frame(width: 2, height: 26)
            .opacity(on ? 1 : 0)
            .onAppear {
                guard !reduceMotion else { return }
                withAnimation(.easeInOut(duration: 0.5).repeatForever()) { on = false }
            }
    }
}

/// A short horizontal shake when an entry was wrong. Reduce Motion: still (the red state and the message remain).
private struct Shake: ViewModifier {
    let trigger: Int
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        content.keyframeAnimator(initialValue: 0.0, trigger: trigger) { view, x in
            view.offset(x: x)
        } keyframes: { _ in
            KeyframeTrack {
                if reduceMotion {
                    LinearKeyframe(0, duration: 0.01)
                } else {
                    LinearKeyframe(-9, duration: 0.05)
                    LinearKeyframe(8, duration: 0.07)
                    LinearKeyframe(-5, duration: 0.07)
                    LinearKeyframe(3, duration: 0.06)
                    SpringKeyframe(0, duration: 0.2)
                }
            }
        }
    }
}

/// Title, then the icon after it ("Continue →").
private struct TrailingIconLabel: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 8) {
            configuration.title
            configuration.icon.font(.system(size: 15, weight: .semibold))
        }
    }
}

// MARK: 3 · You're in

/// About a second on petrol: the dial activates and takes a breath, "You're in" rises under it, then everything hands
/// off to the next step.
private struct YoureInStage: View {
    let name: String?
    let leaving: Bool
    /// The words wait for the dial to arrive, so they never cross.
    @State private var shown = false

    var body: some View {
        VStack(spacing: 26) {
            DialSlot(size: leaving ? 0.1 : CarvisMetrics.dial)
                .frame(width: CarvisMetrics.dial, height: CarvisMetrics.dial)
            VStack(spacing: 8) {
                Text("You’re in")
                    .font(CarvisType.hero)
                    .foregroundStyle(CarvisColor.onVoice)
                    .accessibilityAddTraits(.isHeader)
                if let name, !name.isEmpty {
                    Text(name)
                        .font(CarvisType.detail)
                        .foregroundStyle(CarvisColor.onVoice.opacity(0.75))
                        .transition(.carvisText)
                }
            }
            .opacity(leaving || !shown ? 0 : 1)
            .offset(y: shown ? 0 : Choreography.wordRise)
            .blur(radius: shown ? 0 : Choreography.wordBlur)
            .animation(.carvisStatus, value: name)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task {
            try? await Task.sleep(for: .seconds(0.32))
            withAnimation(.carvisWord) { shown = true }
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: 4 · Choose workspace (P02)

struct WorkspacePickerView: View {
    let store: SessionStore
    @State private var confirmSignOut = false

    var body: some View {
        CarvisScreen {
            CarvisScreenHeader(title: "Your workspace")
                .padding(.top, 12)
            if store.workspaces.isEmpty {
                CarvisStateView(kind: .empty, title: "No workspace yet", message: "Ask your shop owner for an invitation.",
                                icon: CarvisIcon.shop)
            }
            ForEach(Array(store.workspaces.enumerated()), id: \.element.id) { index, workspace in
                Button { store.select(workspace) } label: {
                    WorkspaceCard(workspace: workspace)
                }
                .buttonStyle(.carvisObject)
                .accessibilityLabel("\(WorkspaceCard.name(workspace)), \(WorkspaceCard.roleTitle(workspace.role))")
                .accessibilityHint("Opens this workspace")
                .carvisArrival(index)
            }
            CarvisSectionHeader(title: "More")
            OnboardingEntryButtons(session: store)
                .carvisArrival(store.workspaces.count)
            Button {
                confirmSignOut = true
            } label: {
                Label("Sign out", systemImage: CarvisIcon.signOut)
            }
            .buttonStyle(.carvisQuiet)
            .padding(.top, CarvisSpace.s)
            .confirmationDialog("Sign out of CARVIS?", isPresented: $confirmSignOut, titleVisibility: .visible) {
                Button("Sign out", role: .destructive) { Task { await store.signOut() } }
            }
        }
        .toolbar(.hidden, for: .navigationBar)
        .sensoryFeedback(.selection, trigger: store.selectedWorkspaceID)
    }
}

/// One workspace: what it is (icon), its name, your role, and whether it is simulated.
struct WorkspaceCard: View {
    let workspace: V1.Workspace
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let large = typeSize.isAccessibilitySize
        CarvisObjectCard {
            HStack(spacing: CarvisSpace.m) {
                // At accessibility sizes the name gets the whole width: no badge, and the chip goes under the role.
                if !large {
                    CarvisIconBadge(symbol: workspace.kind == .personal ? CarvisIcon.personal : CarvisIcon.shop, size: 44)
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text(Self.name(workspace))
                        .font(CarvisType.title3)
                        .foregroundStyle(CarvisColor.text)
                    (large ? AnyLayout(VStackLayout(alignment: .leading, spacing: 6))
                        : AnyLayout(HStackLayout(spacing: CarvisSpace.xs))) {
                        Text(detail)
                            .font(CarvisType.detail)
                            .foregroundStyle(CarvisColor.muted)
                        if workspace.demonstration || workspace.simulated == true {
                            CarvisStatusChip(text: "Simulated", tone: .neutral)
                        }
                    }
                }
                Spacer(minLength: 0)
                Image(systemName: CarvisIcon.chevron)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(CarvisColor.muted.opacity(0.7))
            }
        }
    }

    private var detail: String {
        workspace.kind == .personal ? "Your own vehicles" : Self.roleTitle(workspace.role)
    }

    static func name(_ workspace: V1.Workspace) -> String {
        workspace.kind == .personal ? "Personal" : workspace.name
    }

    static func roleTitle(_ role: String) -> String {
        switch role {
        case "owner": "Owner"
        case "admin": "Manager"
        default: "Technician"
        }
    }
}

// MARK: 4 · Coverage before first use (P02b)

/// What CARVIS can answer here, read from `GET /v1/coverage`, never a static promise. An empty list and an
/// unavailable list are said plainly; neither blocks the user from continuing.
struct CoverageDisclosureView: View {
    let store: SessionStore
    @State private var coverage: V1.Coverage?
    @State private var problem: String?

    private var simulated: Bool { store.selectedWorkspace?.simulated == true || store.selectedWorkspace?.demonstration == true }

    var body: some View {
        CarvisScreen(simulated: simulated) {
            if store.workspaces.count > 1 {
                // The same back as every pushed screen: a round chevron, no text (G10).
                Button { store.chooseAnotherWorkspace() } label: {
                    Image(systemName: "chevron.left")
                        .font(.system(size: 17, weight: .semibold))
                        .foregroundStyle(CarvisColor.text)
                        .frame(width: 44, height: 44)
                        .background(CarvisColor.surface, in: Circle())
                }
                .buttonStyle(.carvisObject)
                .accessibilityLabel("Back to workspaces")
            }
            CarvisScreenHeader(title: "What CARVIS covers",
                               subtitle: store.selectedWorkspace.map(WorkspaceCard.name))
                .padding(.top, store.workspaces.count > 1 ? 0 : 12)
            if let coverage {
                if coverage.items.isEmpty {
                    CarvisStateView(kind: .empty, title: "Nothing covered yet",
                                    message: "CARVIS says when it can’t answer.", icon: CarvisIcon.coverage)
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(coverage.byVehicle.enumerated()), id: \.element.vehicle) { index, group in
                            CarvisRow(icon: CarvisIcon.vehicle, title: CoverageSummary.title(group.vehicle),
                                      detail: CoverageSummary.line(group.items),
                                      divider: index < coverage.byVehicle.count - 1)
                                .carvisArrival(index)
                        }
                    }
                }
            } else if let problem {
                CarvisStateView(kind: .offline, title: "Coverage didn’t load", message: problem,
                                actionTitle: "Try again") { Task { await load() } }
            } else {
                CarvisSkeleton(rows: 2, label: "Loading coverage")
            }
            CarvisSectionHeader(title: "Privacy")
            CarvisRow(icon: CarvisIcon.microphone, title: "Microphone only in a call",
                      detail: "Raw audio isn’t kept.", divider: false)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            Button { store.acknowledgeCoverage() } label: {
                Label("Continue", systemImage: CarvisIcon.forward)
                    .labelStyle(TrailingIconLabel())
            }
            .buttonStyle(.carvisPrimary)
            .padding(.horizontal, CarvisMetrics.inset)
            .padding(.top, 8)
            .padding(.bottom, 12)
            .background(CarvisColor.background)
            .accessibilityIdentifier("carvisCoverageContinue")
        }
        .toolbar(.hidden, for: .navigationBar)
        .task(id: store.selectedWorkspaceID) { await load() }
    }

    private func load() async {
        coverage = nil
        problem = nil
        guard let workspace = store.selectedWorkspaceID else { return }
        do {
            coverage = try await store.client.send(.get, "/v1/coverage", workspace: workspace)
        } catch let failure as V1.Failure {
            await store.handle(failure)
            problem = failure == .notFound ? "This server doesn’t list coverage yet." : "CARVIS still says when it can’t answer."
        } catch {
            problem = "CARVIS still says when it can’t answer."
        }
    }
}

/// One line per vehicle: what kinds of answer are covered, counted, never raw IDs ("3 specifications · 1 procedure").
enum CoverageSummary {
    /// The vehicle in words: the server sends vocabulary keys ("simmotors", "sim_one"); never show them raw.
    static func title(_ vehicle: V1.Coverage.Vehicle) -> String {
        let years = vehicle.yearFrom == vehicle.yearTo ? "\(vehicle.yearFrom)" : "\(vehicle.yearFrom)–\(vehicle.yearTo)"
        let words = [vehicle.make, vehicle.model, vehicle.trim, vehicle.engine].compactMap { $0 }.map(VocabularyWords.title)
        return ([years] + words).joined(separator: " ")
    }

    static func line(_ items: [V1.Coverage.Item]) -> String {
        let specs = Set(items.filter { $0.kind == "specification" }.map(\.subject.title)).count
        let procedures = Set(items.filter { $0.kind == "procedure" }.map(\.subject.title)).count
        var parts: [String] = []
        if specs > 0 { parts.append(specs == 1 ? "1 specification" : "\(specs) specifications") }
        if procedures > 0 { parts.append(procedures == 1 ? "1 procedure" : "\(procedures) procedures") }
        if items.contains(where: \.simulated) { parts.append("Simulated") }
        return parts.joined(separator: " · ")
    }
}

// MARK: Signed-in Workspace home and profile

/// The Workspace tab when accounts are on: who and where you are, the active vehicle, Bay Mode, the caller's jobs
/// (M4-9a) and the profile (sign out, switch). A manager in "Manage shop" sees the shop overview instead (M4-10, M03);
/// in "My work" this screen, with only the jobs assigned to them. Profile and the role switch are pushed in the tab's
/// stack (Figma P12, M11).
struct AccountWorkspaceHome: View {
    let store: SessionStore
    var garage: GarageStore?
    var jobs: JobStore?
    var manager: ManagerStore?
    var shellView: Binding<ShellView> = .constant(.myWork)
    var openGarage: () -> Void = {}
    var openJobs: () -> Void = {}
    /// The personal Home's recent answers (H4) and the way to History.
    var history: HistoryStore?
    var openHistory: () -> Void = {}
    /// A job opened from a `carvis://job/<id>` link, pushed in this tab once it has been read.
    var linkedJob: Binding<V1.Job?> = .constant(nil)
    @State private var showProfile = false
    @State private var showSwitch = false
    @State private var path: [JobRoute] = []
    /// Home rows grow into their job (iOS 18 zoom).
    @Namespace private var zoom

    var body: some View {
        Group {
            if store.role == .manager, shellView.wrappedValue == .manageShop, let manager {
                ManagerHomeView(store: manager, openJobs: openJobs, switchView: { showSwitch = true },
                                profile: { showProfile = true }, showProfile: $showProfile, showSwitch: $showSwitch,
                                profileScreen: { AnyView(ProfileView(store: store)) },
                                switchScreen: { AnyView(switchScreen) }, avatarName: personName, linkedJob: linkedJob)
            } else {
                workHome
            }
        }
        .onChange(of: shellView.wrappedValue) { _, _ in
            showSwitch = false
            showProfile = false
        }
        .onChange(of: linkedJob.wrappedValue, initial: true) { _, job in
            // A manager in Manage shop opens it in the overview's own stack (ManagerHomeView).
            guard let job, !(store.role == .manager && shellView.wrappedValue == .manageShop && manager != nil) else { return }
            showProfile = false
            showSwitch = false
            path = [.job(job)]
            linkedJob.wrappedValue = nil
        }
        #if DEBUG
        .onAppear {
            if LabScreens.wants("profile") || LabScreens.screen == "setupshop" || LabScreens.screen == "join" {
                showProfile = true
            }
            if LabScreens.wants("switchview") { showSwitch = true }
        }
        #endif
    }

    private var personName: String? {
        store.me.map { PersonName.display(name: $0.displayName, email: $0.email) }
    }

    private var switchScreen: some View {
        RoleSwitchSheet(shopName: store.selectedWorkspace?.name ?? "Shop", person: store.me?.displayName,
                        simulated: store.selectedWorkspace?.simulated == true, view: shellView)
    }

    private var workHome: some View {
        NavigationStack(path: $path) {
            WorkHome(store: store, garage: garage, jobs: jobs, history: history, openGarage: openGarage, openHistory: openHistory,
                     openProfile: { showProfile = true },
                     switchView: store.role == .manager ? { showSwitch = true } : nil, zoom: zoom)
            .task(id: garage.map(ObjectIdentifier.init)) {
                await garage?.reload()
                await jobs?.reload()
            }
            .refreshable {
                await garage?.reload()
                await jobs?.reload()
            }
            .navigationDestination(for: JobRoute.self) { route in
                if let jobs { destination(route, jobs) }
            }
            .navigationDestination(isPresented: $showProfile) { ProfileView(store: store) }
            .navigationDestination(isPresented: $showSwitch) { switchScreen }
        }
        .environment(\.jobFlow, JobFlowNavigation(backToWork: { path = [] }, open: { path = [.job($0)] }))
    }

    @ViewBuilder
    private func destination(_ route: JobRoute, _ jobs: JobStore) -> some View {
        switch route {
        case .all:
            JobsListView(store: jobs)
        case .new:
            NewJobView(store: jobs) { job, accepted in
                if let next = JobNavigation.afterCreate(path, created: job, accepted: accepted) { path = next }
            }
        case .job(let job):
            JobDetailView(store: jobs, job: job, openGarage: openGarage)
                .carvisZoomDestination(id: job.id, in: zoom)
        }
    }

    private var workspaceLine: String {
        guard let workspace = store.selectedWorkspace else { return "" }
        return "\(WorkspaceCard.name(workspace)) · \(WorkspaceCard.roleTitle(workspace.role))"
    }
}

/// Profile (Figma P12), pushed: who you are and where, then one grouped list of what you can do. Sign out is
/// secondary and asks first.
struct ProfileView: View {
    let store: SessionStore
    @Environment(\.dismiss) private var dismiss
    @State private var confirmSignOut = false

    var body: some View {
        CarvisScreen(simulated: store.selectedWorkspace?.simulated == true) {
            CarvisScreenHeader(title: "Profile")
            if let me = store.me {
                HStack(spacing: CarvisSpace.m) {
                    CarvisAvatar(name: PersonName.display(name: me.displayName, email: me.email), size: 56)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(PersonName.display(name: me.displayName, email: me.email))
                            .font(CarvisType.title3)
                        if let email = me.email {
                            Text(email)
                                .font(CarvisType.detail)
                                .foregroundStyle(CarvisColor.muted)
                        }
                    }
                }
                .accessibilityElement(children: .combine)
                .carvisArrival(0)
            }
            if let workspace = store.selectedWorkspace {
                CarvisSectionHeader(title: "Workspace")
                VStack(spacing: 0) {
                    CarvisRow(icon: workspace.kind == .personal ? CarvisIcon.personal : CarvisIcon.shop,
                              title: WorkspaceCard.name(workspace), detail: WorkspaceCard.roleTitle(workspace.role),
                              accessory: ShopKind(workspace).label != nil || workspace.simulated == true
                                ? .value("Simulated") : .none,
                              divider: store.workspaces.count > 1)
                    if store.workspaces.count > 1 {
                        Button {
                            dismiss()
                            store.chooseAnotherWorkspace()
                        } label: {
                            CarvisRow(icon: CarvisIcon.switchView, title: "Switch workspace", accessory: .chevron,
                                      divider: false)
                        }
                        .buttonStyle(.carvisRow)
                    }
                }
                .carvisArrival(1)
            }
            CarvisSectionHeader(title: "Account")
            VStack(spacing: 0) {
                NavigationLink { PrivacyDataView(session: store) } label: {
                    CarvisRow(icon: CarvisIcon.privacy, title: "Privacy & data", detail: "History, export and deletion",
                              accessory: .chevron)
                }
                .buttonStyle(.carvisRow)
                if let workspace = store.selectedWorkspace, workspace.kind == .shop, workspace.role == "owner" {
                    NavigationLink {
                        ShopOwnersView(session: store, workspaceID: workspace.id, shopName: workspace.name)
                    } label: {
                        CarvisRow(icon: CarvisIcon.owners, title: "Shop owners", accessory: .chevron)
                    }
                    .buttonStyle(.carvisRow)
                }
            }
            .carvisArrival(2)
            CarvisSectionHeader(title: "Shops")
            OnboardingEntryButtons(session: store)
                .carvisArrival(3)
            Button { confirmSignOut = true } label: {
                Label("Sign out", systemImage: CarvisIcon.signOut)
            }
            .buttonStyle(.carvisSecondary)
            .padding(.top, CarvisSpace.m)
            .carvisArrival(4)
            .confirmationDialog("Sign out of CARVIS?", isPresented: $confirmSignOut, titleVisibility: .visible) {
                Button("Sign out", role: .destructive) {
                    Task { await store.signOut() }
                }
            } message: {
                Text("Any call ends, and this iPhone forgets your session.")
            }
        }
        .navigationTitle("Profile")
        .navigationBarTitleDisplayMode(.inline)
    }
}
