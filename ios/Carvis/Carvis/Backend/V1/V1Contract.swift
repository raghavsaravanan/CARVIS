import Foundation

/// Typed pieces of the frozen `/v1` contract (docs/architecture/05-api-v1.md) that every screen shares:
/// the error envelope, pagination, timestamps and the user-scoped reads. Pure Foundation, tested with
/// `swiftc` (ios/Tests/V1ContractTests.swift). Unknown fields are ignored and unknown codes handled by
/// status and `retryable`, as the contract requires.
nonisolated enum V1 {
    /// `{"error": {"code", "message", "request_id", "retryable", "details"?}}`.
    struct ErrorEnvelope: Decodable, Equatable {
        struct Body: Decodable, Equatable {
            let code: String
            let message: String
            let requestID: String?
            let retryable: Bool
            let details: [String: String]?

            enum CodingKeys: String, CodingKey {
                case code, message, retryable, details
                case requestID = "request_id"
            }

            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                code = try c.decode(String.self, forKey: .code)
                message = try c.decode(String.self, forKey: .message)
                requestID = try c.decodeIfPresent(String.self, forKey: .requestID)
                retryable = (try? c.decode(Bool.self, forKey: .retryable)) ?? false
                // `details` values are server-chosen IDs or reason codes; keep only string values.
                if let raw = try? c.decode([String: StringOrOther].self, forKey: .details) {
                    details = raw.compactMapValues(\.string)
                } else {
                    details = nil
                }
            }
        }

        let error: Body
    }

    private struct StringOrOther: Decodable {
        let string: String?
        init(from decoder: Decoder) throws {
            string = try? decoder.singleValueContainer().decode(String.self)
        }
    }

    /// What a failed request means to the app. Screens decide copy from this, never from `message` alone.
    enum Failure: Error, Equatable {
        /// 401: the session is over (expired, signed out elsewhere, account not active).
        case unauthorized
        /// 404: not visible to the caller (never "forbidden by someone else's data").
        case notFound
        /// 403.
        case forbidden
        /// 409 with its code (for example `vehicle_version_conflict`, `shop_needs_owner`).
        case conflict(code: String, details: [String: String])
        /// 422 with its code (`validation_failed`, `vin_invalid`, …).
        case invalid(code: String, details: [String: String])
        /// 426: this app version is no longer supported.
        case unsupportedClient
        /// 429.
        case rateLimited
        /// 5xx or `retryable`: try later.
        case unavailable(code: String, retryable: Bool)
        /// No HTTP answer (offline, timeout, TLS).
        case transport
        /// A 2xx body that does not match the contract.
        case malformedResponse

        var isRetryable: Bool {
            switch self {
            case .rateLimited, .transport: true
            case .unavailable(_, let retryable): retryable
            default: false
            }
        }

        /// Maps an HTTP status and optional envelope to a failure. Unknown codes fall back to the status.
        static func from(status: Int, body: Data?) -> Failure {
            let envelope = body.flatMap { try? JSONDecoder().decode(ErrorEnvelope.self, from: $0) }?.error
            let code = envelope?.code ?? ""
            let details = envelope?.details ?? [:]
            switch status {
            case 401: return .unauthorized
            case 403: return .forbidden
            case 404: return .notFound
            case 409: return .conflict(code: code, details: details)
            case 400, 413, 422: return .invalid(code: code.isEmpty ? "validation_failed" : code, details: details)
            case 426: return .unsupportedClient
            case 429: return .rateLimited
            case 500...599: return .unavailable(code: code.isEmpty ? "server_error" : code,
                                                retryable: envelope?.retryable ?? (status == 503))
            default: return .unavailable(code: code.isEmpty ? "server_error" : code, retryable: envelope?.retryable ?? false)
            }
        }
    }

    /// `{"items": [...], "next_cursor": string | null}`.
    struct Page<Item: Decodable>: Decodable {
        let items: [Item]
        let nextCursor: String?

        enum CodingKeys: String, CodingKey {
            case items
            case nextCursor = "next_cursor"
        }
    }

    /// `GET /v1/me`.
    struct Me: Decodable, Equatable {
        struct Features: Decodable, Equatable {
            let feedbackComment: Bool
            enum CodingKeys: String, CodingKey { case feedbackComment = "feedback_comment" }
        }

        let id: String
        let email: String?
        let displayName: String?
        let features: Features?

        enum CodingKeys: String, CodingKey {
            case id, email, features
            case displayName = "display_name"
        }
    }

    /// An item of `GET /v1/workspaces`.
    struct Workspace: Decodable, Equatable, Identifiable {
        enum Kind: Equatable {
            case personal, shop, other(String)
        }

        let id: String
        let kind: Kind
        let name: String
        let role: String
        /// Stage S marker (additive, M4-2). Absent from an older server: treated as not known, so the app
        /// never claims a real workspace is real evidence either; screens label only what the server says.
        let simulated: Bool?
        /// A user's own simulated shop for rehearsing onboarding (additive, M4-8b). Absent from an older server: false.
        let demonstration: Bool

        enum CodingKeys: String, CodingKey { case id, kind, name, role, simulated, demonstration }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            let raw = try c.decode(String.self, forKey: .kind)
            kind = raw == "personal" ? .personal : raw == "shop" ? .shop : .other(raw)
            name = try c.decode(String.self, forKey: .name)
            role = try c.decode(String.self, forKey: .role)
            simulated = try c.decodeIfPresent(Bool.self, forKey: .simulated)
            demonstration = try c.decodeIfPresent(Bool.self, forKey: .demonstration) ?? false
        }

        init(id: String, kind: Kind, name: String, role: String, simulated: Bool?, demonstration: Bool = false) {
            self.id = id
            self.kind = kind
            self.name = name
            self.role = role
            self.simulated = simulated
            self.demonstration = demonstration
        }
    }

    /// `GET /v1/me/deletion`.
    struct Deletion: Decodable, Equatable {
        let status: String
        let deleteAfter: String?
        enum CodingKeys: String, CodingKey {
            case status
            case deleteAfter = "delete_after"
        }
    }

    /// `GET /v1/coverage` (M4-2): what the selected workspace's Brain can answer. Listing is not a promise
    /// that every question is answered; the server's gate decides per question.
    struct Coverage: Decodable, Equatable {
        struct Vehicle: Decodable, Equatable, Hashable {
            let make: String
            let model: String
            let yearFrom: Int
            let yearTo: Int
            let trim: String?
            let engine: String?
            enum CodingKeys: String, CodingKey {
                case make, model, trim, engine
                case yearFrom = "year_from"
                case yearTo = "year_to"
            }

            var title: String {
                let years = yearFrom == yearTo ? "\(yearFrom)" : "\(yearFrom)–\(yearTo)"
                return [years, make, model, trim, engine].compactMap { $0 }.joined(separator: " ")
            }
        }

        struct Subject: Decodable, Equatable, Hashable {
            let component: String
            let operation: String?
            let property: String?
            let axle: String?
            let side: String?
            let level: String?
            let depth: String?

            /// Vocabulary keys shown as words ("brake_pad" → "brake pad").
            var title: String {
                [axle, side, component, property, operation].compactMap { $0 }
                    .map { $0.replacingOccurrences(of: "_", with: " ") }.joined(separator: " ")
            }
        }

        struct Item: Decodable, Equatable, Hashable {
            let vehicle: Vehicle
            let kind: String
            let subject: Subject
            let simulated: Bool
        }

        let items: [Item]

        /// Items grouped per vehicle, in first-seen order, for the disclosure list.
        var byVehicle: [(vehicle: Vehicle, items: [Item])] {
            var order: [Vehicle] = []
            var groups: [Vehicle: [Item]] = [:]
            for item in items {
                if groups[item.vehicle] == nil { order.append(item.vehicle) }
                groups[item.vehicle, default: []].append(item)
            }
            return order.map { ($0, groups[$0] ?? []) }
        }

        var anySimulated: Bool { items.contains(where: \.simulated) }
    }

    /// `X-Client-Version`: `MAJOR.MINOR.PATCH`, three non-negative integers. `1.0` becomes `1.0.0`;
    /// anything unusable becomes `0.0.0`, which a server enforcing a minimum rejects visibly (426).
    static func clientVersion(from bundleVersion: String?) -> String {
        let parts = (bundleVersion ?? "").split(separator: ".", omittingEmptySubsequences: false)
        guard (1...3).contains(parts.count),
              parts.allSatisfy({ !$0.isEmpty && $0.allSatisfy(\.isASCII) && $0.allSatisfy(\.isNumber) }) else {
            return "0.0.0"
        }
        let numbers = parts.map { String(Int($0) ?? 0) } + Array(repeating: "0", count: 3 - parts.count)
        return numbers.joined(separator: ".")
    }

    /// Timestamps are `YYYY-MM-DDTHH:MM:SSZ`.
    static func date(_ text: String?) -> Date? {
        guard let text else { return nil }
        return ISO8601DateFormatter().date(from: text)
    }
}
