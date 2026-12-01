import Foundation
import MatrixRustSDK

/// Thin wrapper over matrix-rust-sdk (the Rust core Element X uses), enough
/// to prove the two-phone scenario: enrol a child's phone, open an encrypted
/// conversation with an approved friend, send and receive.
///
/// Encryption (Olm/Megolm, device keys, key backup) is entirely inside the
/// SDK. The homeserver refuses plaintext messages, so an app bug that tried
/// to send in clear would fail loudly instead of leaking.
///
/// Status: written against matrix-sdk-ffi at the pinned tag but not compiled
/// in this PR (no macOS runner in the prototype thread). The Rust check in
/// ../../e2ee-check runs the same flow on the same core and passes.
public actor MessagingClient {
    public let client: Client
    private var syncService: SyncService?

    /// Store under Application Support/messaging/<userId>; the SDK encrypts
    /// nothing at rest by itself, so pass a passphrase kept in the Keychain
    /// (KeychainService) in the real app.
    public static func enrol(
        homeserver: URL, loginToken: String, deviceName: String, storeRoot: URL
    ) async throws -> MessagingClient {
        let api = FamilyAPI(homeserver: homeserver)
        let session = try await api.redeem(loginToken: loginToken, deviceName: deviceName)

        let store = storeRoot.appending(path: session.userId)
        try FileManager.default.createDirectory(at: store, withIntermediateDirectories: true)
        let client = try await ClientBuilder()
            .homeserverUrl(url: homeserver.absoluteString)
            .sessionPaths(dataPath: store.appending(path: "data").path(), cachePath: store.appending(path: "cache").path())
            // Synapse serves Simplified Sliding Sync natively: no proxy.
            .slidingSyncVersionBuilder(versionBuilder: .discover)
            .build()

        try await client.restoreSession(session: Session(
            accessToken: session.accessToken,
            refreshToken: nil,
            userId: session.userId,
            deviceId: session.deviceId,
            homeserverUrl: homeserver.absoluteString,
            oauthData: nil,
            slidingSyncVersion: .unstable  // Synapse: org.matrix.simplified_msc3575
        ))
        return MessagingClient(client: client)
    }

    init(client: Client) { self.client = client }

    public func start() async throws {
        let service = try await client.syncService().finish()
        await service.start()
        syncService = service
    }

    /// Opens (or reopens) an encrypted one-to-one with an approved contact.
    /// Refused with `contact_not_approved` until both families approved.
    public func openConversation(with userId: String) async throws -> Room {
        let roomId = try await client.createRoom(request: CreateRoomParameters(
            name: nil,
            isEncrypted: true,
            isDirect: true,
            visibility: .private,
            preset: .trustedPrivateChat,
            invite: [userId]
        ))
        guard let room = try client.getRoom(roomId: roomId) else { throw MessagingError.roomNotSynced }
        return room
    }

    public func send(_ text: String, in room: Room) async throws {
        let timeline = try await room.timeline()
        _ = try await timeline.send(msg: messageEventContentFromMarkdown(md: text))
    }

    /// Streams decrypted text messages of a room.
    public func messages(in room: Room) async throws -> AsyncStream<(sender: String, body: String)> {
        let timeline = try await room.timeline()
        let (stream, continuation) = AsyncStream<(sender: String, body: String)>.makeStream()
        let listener = TextListener { continuation.yield($0) }
        let handle = await timeline.addListener(listener: listener)
        continuation.onTermination = { _ in handle.cancel() }
        return stream
    }

    public enum MessagingError: Error { case roomNotSynced }
}

private final class TextListener: TimelineListener, @unchecked Sendable {
    let onText: ((sender: String, body: String)) -> Void
    init(onText: @escaping ((sender: String, body: String)) -> Void) { self.onText = onText }

    func onUpdate(diff: [TimelineDiff]) {
        for change in diff {
            let items: [TimelineItem]
            switch change {
            case .append(let values), .reset(let values): items = values
            case .pushBack(let value), .pushFront(let value), .insert(_, let value), .set(_, let value): items = [value]
            default: items = []
            }
            for item in items {
                guard let event = item.asEvent(),
                      case .msgLike(let content) = event.content,
                      case .message(let message) = content.kind,
                      case .text(let text) = message.msgType else { continue }
                onText((event.sender, text.body))
            }
        }
    }
}
