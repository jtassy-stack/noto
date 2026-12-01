#![recursion_limit = "256"]

//! End-to-end encryption check for the nōto messaging prototype.
//!
//! Two children of two families, linked by the double parental approval,
//! exchange a message through the prototype homeserver using matrix-rust-sdk
//! (the core that the Swift and Kotlin SDKs wrap). The program:
//!   1. creates both families and children through the family API,
//!   2. links the children (both parents approve),
//!   3. logs both children in with their one-time login token,
//!   4. Léa opens an encrypted DM with Tom and sends a message,
//!   5. Tom's client receives and decrypts it,
//!   6. prints the room id so `run.sh` can check the server database only
//!      holds ciphertext.
//!
//! Usage: noto-e2ee-check [homeserver_url] (default http://127.0.0.1:8008)

use std::time::Duration;

use anyhow::{Context, Result, bail};
use matrix_sdk::{
    Client, Room,
    config::SyncSettings,
    ruma::{
        OwnedUserId, UserId,
        events::room::member::MembershipState,
        events::room::message::{MessageType, OriginalSyncRoomMessageEvent, RoomMessageEventContent},
    },
};
use serde_json::{Value, json};
use tokio::sync::mpsc;

const SECRET_MESSAGE: &str = "Rendez-vous au CDI à 13h, prends ton cahier de SVT 🧪";

struct Api {
    hs: String,
    http: reqwest::Client,
}

impl Api {
    async fn post(&self, path: &str, token: &str, body: Value) -> Result<Value> {
        let res = self
            .http
            .post(format!("{}{}", self.hs, path))
            .bearer_auth(token)
            .json(&body)
            .send()
            .await?;
        let status = res.status();
        let value: Value = res.json().await?;
        if !status.is_success() {
            bail!("{path}: {status} {value}");
        }
        Ok(value)
    }
}

async fn login(hs: &str, login_token: &str, dir: &std::path::Path, device: &str) -> Result<Client> {
    let client = Client::builder().homeserver_url(hs).sqlite_store(dir, None).build().await?;
    client.matrix_auth().login_token(login_token).initial_device_display_name(device).await?;
    // Uploads device keys and one-time keys before anyone tries to encrypt to us.
    client.sync_once(SyncSettings::default()).await?;
    client.encryption().wait_for_e2ee_initialization_tasks().await;
    Ok(client)
}

/// Parent account token: families are created with a login token that the
/// parent's own app would redeem; here we redeem it with a throwaway client.
async fn parent_access_token(hs: &str, login_token: &str, dir: &std::path::Path) -> Result<String> {
    let client = Client::builder().homeserver_url(hs).sqlite_store(dir, None).build().await?;
    client.matrix_auth().login_token(login_token).await?;
    Ok(client.access_token().context("no access token")?)
}

#[tokio::main]
async fn main() -> Result<()> {
    let hs = std::env::args().nth(1).unwrap_or_else(|| "http://127.0.0.1:8008".into());
    let secret = std::env::var("BOOTSTRAP_SECRET").unwrap_or_else(|_| "dev-bootstrap-secret-change-me".into());
    let api = Api { hs: hs.clone(), http: reqwest::Client::new() };
    let tmp = tempfile::tempdir()?;
    let d = |n: &str| tmp.path().join(n);

    // 1. Two families, one child each.
    let martin = api.post("/_noto/v1/families", &secret, json!({"parent_name": "Parent Martin"})).await?;
    let dubois = api.post("/_noto/v1/families", &secret, json!({"parent_name": "Parent Dubois"})).await?;
    let martin_tok = parent_access_token(&hs, martin["login_token"].as_str().unwrap(), &d("pm")).await?;
    let dubois_tok = parent_access_token(&hs, dubois["login_token"].as_str().unwrap(), &d("pd")).await?;
    let lea = api.post("/_noto/v1/children", &martin_tok, json!({"name": "Léa"})).await?;
    let tom = api.post("/_noto/v1/children", &dubois_tok, json!({"name": "Tom"})).await?;
    let tom_id: OwnedUserId = UserId::parse(tom["user_id"].as_str().unwrap())?;

    // 2. Double accord: Tom's parent hands out his code, Léa's parent enters
    //    it (counts as the Martin approval), then Parent Dubois approves.
    let code = api.post("/_noto/v1/friend-codes", &dubois_tok, json!({"child": tom_id})).await?;
    let link = api
        .post("/_noto/v1/links", &martin_tok, json!({"child": lea["user_id"], "code": code["code"]}))
        .await?;
    let link_id = link["link"]["id"].as_str().unwrap().to_owned();
    let link = api.post(&format!("/_noto/v1/links/{link_id}/approve"), &dubois_tok, json!({})).await?;
    if link["link"]["active"] != json!(true) {
        bail!("link not active: {link}");
    }
    println!("ok    double accord: Léa ↔ Tom approved by both families");

    // 3. Children's phones redeem their one-time login tokens.
    let lea_c = login(&hs, lea["login_token"].as_str().unwrap(), &d("lea"), "iPhone de Léa").await?;
    let tom_c = login(&hs, tom["login_token"].as_str().unwrap(), &d("tom"), "Android de Tom").await?;
    println!("ok    both children logged in, device keys uploaded");

    // Tom auto-joins invites and forwards decrypted texts to the channel.
    let (tx, mut rx) = mpsc::unbounded_channel::<String>();
    tom_c.add_event_handler(move |ev: OriginalSyncRoomMessageEvent| {
        let tx = tx.clone();
        async move {
            if let MessageType::Text(t) = ev.content.msgtype {
                let _ = tx.send(t.body);
            }
        }
    });
    let tom_sync = tom_c.clone();
    let tom_task = tokio::spawn(async move {
        loop {
            if let Ok(resp) = tom_sync.sync_once(SyncSettings::default().timeout(Duration::from_secs(2))).await {
                for room_id in resp.rooms.invited.keys() {
                    if let Some(room) = tom_sync.get_room(room_id) {
                        let _ = room.join().await;
                    }
                }
            }
        }
    });

    // 4. Léa opens an encrypted DM and waits for Tom to join.
    let room: Room = lea_c.create_dm(&tom_id).await?;
    println!("ok    Léa created DM {}", room.room_id());
    let mut joined = false;
    for _ in 0..30 {
        lea_c.sync_once(SyncSettings::default().timeout(Duration::from_secs(1))).await?;
        let tom_joined = room
            .get_member_no_sync(&tom_id)
            .await?
            .is_some_and(|m| *m.membership() == MembershipState::Join);
        if tom_joined {
            joined = true;
            break;
        }
    }
    if !joined {
        bail!("Tom never joined");
    }
    if !room.latest_encryption_state().await?.is_encrypted() {
        bail!("room is not encrypted");
    }
    println!("ok    Tom joined, room is encrypted");

    room.send(RoomMessageEventContent::text_plain(SECRET_MESSAGE)).await?;
    println!("ok    Léa sent her message (encrypted by the SDK, Megolm)");

    // 5. Tom decrypts.
    let got = tokio::time::timeout(Duration::from_secs(30), rx.recv()).await?.context("channel closed")?;
    tom_task.abort();
    if got != SECRET_MESSAGE {
        bail!("Tom decrypted something else: {got}");
    }
    println!("ok    Tom's client decrypted: « {got} »");

    // 6. Hand over to run.sh for the server-side check.
    println!("ROOM_ID={}", room.room_id());
    println!("SECRET={SECRET_MESSAGE}");
    Ok(())
}
