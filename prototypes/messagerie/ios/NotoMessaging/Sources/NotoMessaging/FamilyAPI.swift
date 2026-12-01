import Foundation

/// Client for the family API served by the homeserver module
/// (`server/noto_family`). Plain URLSession, no SDK: this is the part that is
/// nōto-specific (accounts, friend codes, double approval, parent overview).
public struct FamilyAPI: Sendable {
    public let homeserver: URL
    public var accessToken: String?

    public init(homeserver: URL, accessToken: String? = nil) {
        self.homeserver = homeserver
        self.accessToken = accessToken
    }

    // MARK: Types

    public struct Created: Decodable, Sendable {
        public let userId: String
        public let loginToken: String
        enum CodingKeys: String, CodingKey { case userId = "user_id", loginToken = "login_token" }
    }

    public struct FriendCode: Decodable, Sendable {
        public let code: String
        public let expiresTs: Int64
        enum CodingKeys: String, CodingKey { case code, expiresTs = "expires_ts" }
    }

    /// What a parent sees for each contact of their child. No message content
    /// exists on the server side, so none can appear here.
    public struct Link: Decodable, Sendable, Identifiable {
        public let id: String
        public let active: Bool
        public let revoked: Bool
        public let child: String?
        public let childName: String?
        public let contact: String?
        public let contactName: String?
        public let approvedByUs: Bool?
        public let approvedByThem: Bool?
        enum CodingKeys: String, CodingKey {
            case id, active, revoked, child, contact
            case childName = "child_name", contactName = "contact_name"
            case approvedByUs = "approved_by_us", approvedByThem = "approved_by_them"
        }
    }

    public struct Session: Decodable, Sendable {
        public let accessToken: String
        public let userId: String
        public let deviceId: String
        enum CodingKeys: String, CodingKey {
            case accessToken = "access_token", userId = "user_id", deviceId = "device_id"
        }
    }

    // MARK: Enrollment

    /// Redeems a one-time `m.login.token` (shown as a QR code on the parent's
    /// phone) into a Matrix session for this device.
    ///
    /// matrix-rust-sdk's FFI exposes password, JWT and OAuth logins but not
    /// `m.login.token`, so this single call is done here and the result is
    /// handed to `Client.restoreSession`. In the product this becomes OAuth
    /// (Matrix Authentication Service), see the README.
    public func redeem(loginToken: String, deviceName: String) async throws -> Session {
        try await request("POST", "/_matrix/client/v3/login", body: [
            "type": "m.login.token",
            "token": loginToken,
            "initial_device_display_name": deviceName,
        ], authenticated: false)
    }

    // MARK: Parent

    public func createChild(name: String) async throws -> Created {
        try await request("POST", "/_noto/v1/children", body: ["name": name])
    }

    public func links() async throws -> [Link] {
        struct R: Decodable { let links: [Link] }
        let r: R = try await request("GET", "/_noto/v1/links")
        return r.links
    }

    public func approve(linkId: String) async throws {
        let _: [String: AnyDecodable] = try await request("POST", "/_noto/v1/links/\(linkId)/approve", body: [:])
    }

    public func revoke(linkId: String) async throws {
        let _: [String: AnyDecodable] = try await request("POST", "/_noto/v1/links/\(linkId)/revoke", body: [:])
    }

    // MARK: Child (or parent on behalf of a child)

    public func friendCode(child: String? = nil) async throws -> FriendCode {
        try await request("POST", "/_noto/v1/friend-codes", body: child.map { ["child": $0] } ?? [:])
    }

    public func addFriend(code: String, child: String? = nil) async throws -> Link {
        struct R: Decodable { let link: Link }
        var body = ["code": code]
        if let child { body["child"] = child }
        let r: R = try await request("POST", "/_noto/v1/links", body: body)
        return r.link
    }

    // MARK: Plumbing

    public struct APIError: Error, Sendable {
        public let status: Int
        public let errcode: String?
        /// `contact_not_approved`, `room_member_not_approved`,
        /// `encrypted_messages_only`… set by the policy module.
        public let notoReason: String?
    }

    private func request<T: Decodable>(
        _ method: String, _ path: String, body: [String: String]? = nil, authenticated: Bool = true
    ) async throws -> T {
        var req = URLRequest(url: homeserver.appending(path: path))
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if authenticated, let accessToken {
            req.setValue("Bearer \(accessToken)", forHTTPHeaderField: "Authorization")
        }
        if let body { req.httpBody = try JSONEncoder().encode(body) }
        let (data, response) = try await URLSession.shared.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let err = try? JSONDecoder().decode([String: AnyDecodable].self, from: data)
            throw APIError(status: status, errcode: err?["errcode"]?.string, notoReason: err?["noto_reason"]?.string)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}

/// Minimal "any JSON value" for error bodies.
public struct AnyDecodable: Decodable, Sendable {
    public let string: String?
    public init(from decoder: Decoder) throws {
        string = try? decoder.singleValueContainer().decode(String.self)
    }
}
