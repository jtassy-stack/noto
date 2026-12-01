package fr.noto.messaging

// Android counterpart of ios/NotoMessaging: same Rust core, same family API,
// same flow. Written against matrix-sdk-ffi at the pinned tag, not compiled
// in this PR (see README: compile check is step 1 of the device test).

import java.io.File
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.matrix.rustcomponents.sdk.Client
import org.matrix.rustcomponents.sdk.ClientBuilder
import org.matrix.rustcomponents.sdk.CreateRoomParameters
import org.matrix.rustcomponents.sdk.MessageType
import org.matrix.rustcomponents.sdk.MsgLikeKind
import org.matrix.rustcomponents.sdk.Room
import org.matrix.rustcomponents.sdk.RoomPreset
import org.matrix.rustcomponents.sdk.RoomVisibility
import org.matrix.rustcomponents.sdk.Session
import org.matrix.rustcomponents.sdk.SlidingSyncVersion
import org.matrix.rustcomponents.sdk.SlidingSyncVersionBuilder
import org.matrix.rustcomponents.sdk.SyncService
import org.matrix.rustcomponents.sdk.TimelineDiff
import org.matrix.rustcomponents.sdk.TimelineItem
import org.matrix.rustcomponents.sdk.TimelineItemContent
import org.matrix.rustcomponents.sdk.TimelineListener
import org.matrix.rustcomponents.sdk.messageEventContentFromMarkdown

/** Family API (server/noto_family). Blocking OkHttp: call from Dispatchers.IO. */
class FamilyApi(private val homeserver: String, var accessToken: String? = null) {
    private val http = OkHttpClient()
    private val json = Json { ignoreUnknownKeys = true }

    @Serializable data class LoginResponse(val access_token: String, val user_id: String, val device_id: String)

    class ApiError(val status: Int, val notoReason: String?) : Exception("HTTP $status ${notoReason ?: ""}")

    private fun call(method: String, path: String, body: JsonObject? = null, auth: Boolean = true): String {
        val req = Request.Builder().url(homeserver.trimEnd('/') + path)
            .method(method, body?.toString()?.toRequestBody("application/json".toMediaType()))
        if (auth) accessToken?.let { req.header("Authorization", "Bearer $it") }
        http.newCall(req.build()).execute().use { res ->
            val text = res.body.string()
            if (!res.isSuccessful) {
                val reason = runCatching { json.parseToJsonElement(text) as JsonObject }
                    .getOrNull()?.get("noto_reason")?.jsonPrimitive?.content
                throw ApiError(res.code, reason)
            }
            return text
        }
    }

    /** One-time login token from the parent's QR code → session for this phone. */
    fun redeem(loginToken: String, deviceName: String): LoginResponse = json.decodeFromString(
        call("POST", "/_matrix/client/v3/login", buildJsonObject {
            put("type", "m.login.token"); put("token", loginToken)
            put("initial_device_display_name", deviceName)
        }, auth = false)
    )

    fun friendCode(): String =
        (json.parseToJsonElement(call("POST", "/_noto/v1/friend-codes", buildJsonObject {})) as JsonObject)["code"]!!.jsonPrimitive.content

    /** Child enters a friend's code: creates a request both parents must approve. */
    fun addFriend(code: String): String = call("POST", "/_noto/v1/links", buildJsonObject { put("code", code) })
}

class NotoMessaging private constructor(val client: Client) {
    private var sync: SyncService? = null

    companion object {
        suspend fun enrol(homeserver: String, loginToken: String, deviceName: String, storeRoot: File): NotoMessaging {
            val s = FamilyApi(homeserver).redeem(loginToken, deviceName)
            val dir = File(storeRoot, s.user_id).apply { mkdirs() }
            val client = ClientBuilder()
                .homeserverUrl(homeserver)
                .sessionPaths(File(dir, "data").path, File(dir, "cache").path)
                .slidingSyncVersionBuilder(SlidingSyncVersionBuilder.DISCOVER)
                .build()
            client.restoreSession(
                Session(
                    accessToken = s.access_token, refreshToken = null, userId = s.user_id,
                    deviceId = s.device_id, homeserverUrl = homeserver, oauthData = null,
                    slidingSyncVersion = SlidingSyncVersion.UNSTABLE,
                )
            )
            return NotoMessaging(client)
        }
    }

    suspend fun start() {
        sync = client.syncService().finish().also { it.start() }
    }

    suspend fun openConversation(userId: String): Room {
        val roomId = client.createRoom(
            CreateRoomParameters(
                name = null, isEncrypted = true, isDirect = true,
                visibility = RoomVisibility.Private, preset = RoomPreset.TRUSTED_PRIVATE_CHAT,
                invite = listOf(userId),
            )
        )
        return client.getRoom(roomId) ?: error("room not synced yet")
    }

    suspend fun send(room: Room, text: String) {
        room.timeline().send(messageEventContentFromMarkdown(text))
    }

    fun messages(room: Room): Flow<Pair<String, String>> = callbackFlow {
        val timeline = room.timeline()
        val handle = timeline.addListener(object : TimelineListener {
            override fun onUpdate(diff: List<TimelineDiff>) {
                diff.flatMap { d ->
                    when (d) {
                        is TimelineDiff.Append -> d.values
                        is TimelineDiff.Reset -> d.values
                        is TimelineDiff.PushBack -> listOf(d.value)
                        is TimelineDiff.PushFront -> listOf(d.value)
                        is TimelineDiff.Insert -> listOf(d.value)
                        is TimelineDiff.Set -> listOf(d.value)
                        else -> emptyList<TimelineItem>()
                    }
                }.forEach { item ->
                    val ev = item.asEvent() ?: return@forEach
                    val msgLike = ev.content as? TimelineItemContent.MsgLike ?: return@forEach
                    val msg = msgLike.content.kind as? MsgLikeKind.Message ?: return@forEach
                    val text = msg.content.msgType as? MessageType.Text ?: return@forEach
                    trySend(ev.sender to text.content.body)
                }
            }
        })
        awaitClose { handle.cancel() }
    }
}
