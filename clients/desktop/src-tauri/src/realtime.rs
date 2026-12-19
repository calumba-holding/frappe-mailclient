//! One authenticated Engine.IO 4 WebSocket for the visible thread. Mailbox data
//! and outbox replay remain the responsibility of the background sync engine.
use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use std::time::Duration;
use tokio::net::TcpStream;
use tokio::sync::watch;
use tokio::time::{sleep, sleep_until, timeout, Instant};
use tokio_tungstenite::tungstenite::{
    client::IntoClientRequest, http::HeaderValue, protocol::WebSocketConfig, Message,
};
use tokio_tungstenite::{connect_async_with_config, MaybeTlsStream, WebSocketStream};
use url::Url;

type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;
type Selection = watch::Receiver<Option<Room>>;
const HANDSHAKE: Duration = Duration::from_secs(12);

#[derive(Clone, PartialEq)]
pub struct Site {
    pub server: String,
    pub user: String,
    namespace: String,
}

#[derive(Clone)]
pub struct Room {
    site: Site,
    thread: String,
    session: String,
    typing: Option<Instant>,
}

pub struct Realtime(watch::Sender<Option<Room>>);

impl Realtime {
    pub fn new() -> (Self, Selection) {
        let (tx, rx) = watch::channel(None);
        (Self(tx), rx)
    }

    pub fn clear(&self) {
        self.0.send_replace(None);
    }

    pub fn retain_profile(&self, server: &str, user: &str) {
        self.0.send_if_modified(|current| {
            if current
                .as_ref()
                .is_some_and(|room| room.site.server != server || room.site.user != user)
            {
                *current = None;
                return true;
            }
            false
        });
    }

    pub fn update(
        &self,
        server: String,
        user: String,
        sitename: String,
        thread: Option<String>,
        session: String,
        typing: bool,
    ) -> Result<(), String> {
        let Some(thread) = thread else {
            // A delayed cleanup from the old view must not close a newer one.
            self.0.send_if_modified(|current| {
                if current.as_ref().is_some_and(|room| room.session == session) {
                    *current = None;
                    return true;
                }
                false
            });
            return Ok(());
        };
        let server = crate::config::normalize_server_url(&server)?;
        let namespace = if sitename.is_empty() {
            Url::parse(&server)
                .ok()
                .and_then(|u| u.host_str().map(str::to_owned))
                .unwrap_or_default()
        } else {
            sitename
        };
        if namespace.is_empty()
            || !namespace
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b".-_".contains(&c))
            || user.is_empty()
            || user == "Guest"
            || thread.is_empty()
            || session.is_empty()
        {
            return Err("Invalid realtime subscription".into());
        }
        self.0.send_replace(Some(Room {
            site: Site {
                server,
                user,
                namespace,
            },
            thread,
            session,
            typing: typing.then(Instant::now),
        }));
        Ok(())
    }
}

impl Room {
    fn event(&self, kind: &str) -> Value {
        json!({"session_id": self.session, "thread_id": self.thread, "kind": kind})
    }

    fn activity(&self, body: &str) -> Option<Value> {
        let (name, data): (String, Value) = serde_json::from_str(body).ok()?;
        if data.get("thread_id")?.as_str()? != self.thread {
            return None;
        }
        match name.as_str() {
            "mailclient:presence" => {
                let viewers = data.get("viewers")?.as_array()?;
                if !viewers.iter().any(|v| v.as_str() == Some(&self.site.user)) {
                    return None;
                }
                let mut event = self.event("presence");
                event["viewers"] =
                    json!(viewers.iter().filter_map(Value::as_str).collect::<Vec<_>>());
                Some(event)
            }
            "mailclient:typing" => {
                let mut event = self.event("typing");
                event["user"] = json!(data.get("user")?.as_str()?);
                event["typing"] = json!(data.get("typing")?.as_bool()?);
                Some(event)
            }
            _ => None,
        }
    }

    async fn send(&self, socket: &mut Socket, name: &str) -> Option<()> {
        let data = json!([format!("mailclient:{name}"), self.thread]);
        write(socket, format!("42/{},{data}", self.site.namespace)).await
    }
}

async fn write(socket: &mut Socket, text: String) -> Option<()> {
    timeout(Duration::from_secs(5), socket.send(Message::text(text)))
        .await
        .ok()?
        .ok()
}

async fn connect(site: &Site, cookie: HeaderValue) -> Option<(Socket, Duration)> {
    // The pinned HTTP origin is the only destination. The namespace never
    // determines the host, and connect_async does not follow redirects.
    let mut url = Url::parse(&site.server)
        .ok()?
        .join("/socket.io/?EIO=4&transport=websocket")
        .ok()?;
    url.set_scheme(if url.scheme() == "https" { "wss" } else { "ws" })
        .ok()?;
    let mut request = url.as_str().into_client_request().ok()?;
    request
        .headers_mut()
        .insert("origin", site.server.parse().ok()?);
    request.headers_mut().insert("cookie", cookie);
    let config = WebSocketConfig::default().max_message_size(Some(1024 * 1024));
    let (mut socket, _) = connect_async_with_config(request, Some(config), true)
        .await
        .ok()?;
    let open = socket.next().await?.ok()?.into_text().ok()?;
    let params: Value = serde_json::from_str(open.strip_prefix('0')?).ok()?;
    let interval = params["pingInterval"]
        .as_u64()?
        .saturating_add(params["pingTimeout"].as_u64()?);
    let hello = format!("40/{},", site.namespace);
    write(&mut socket, hello.clone()).await?;
    let answer = socket.next().await?.ok()?.into_text().ok()?;
    if !answer.starts_with(&hello) {
        return None;
    }
    Some((
        socket,
        Duration::from_millis(interval.clamp(1_000, 120_000)),
    ))
}

async fn listen(
    targets: &mut Selection,
    room: &mut Room,
    mut socket: Socket,
    heartbeat: Duration,
    disconnected: Option<Instant>,
    current: impl Fn() -> bool,
    emit: &impl Fn(Value),
) -> Option<()> {
    let events = format!("42/{},", room.site.namespace);
    let mut deadline = Instant::now() + HANDSHAKE;
    let mut joined = false;
    let mut sent_typing = false;
    room.send(&mut socket, "join_thread").await?;
    loop {
        tokio::select! {
            _ = sleep_until(deadline) => return None,
            changed = targets.changed() => {
                changed.ok()?;
                let next = targets.borrow_and_update().clone()?;
                if next.site != room.site || !current() { return None; }
                if next.thread != room.thread || next.session != room.session {
                    if sent_typing { room.send(&mut socket, "typing_stop").await?; }
                    room.send(&mut socket, "leave_thread").await?;
                    next.send(&mut socket, "join_thread").await?;
                    deadline = Instant::now() + HANDSHAKE;
                    joined = false;
                    sent_typing = false;
                }
                *room = next;
            }
            incoming = socket.next() => {
                let text = match incoming?.ok()? {
                    Message::Text(text) => text,
                    Message::Close(_) => return None,
                    _ => continue,
                };
                if !current() { return None; }
                if text == "2" {
                    write(&mut socket, "3".into()).await?;
                    if joined { deadline = Instant::now() + heartbeat; }
                    continue;
                }
                if text == "1" || text.starts_with("41") || text.starts_with("44") { return None; }
                let Some(event) = text.strip_prefix(&events).and_then(|body| room.activity(body)) else { continue };
                // Frappe sends the joining user's presence only after authorizing the room.
                let first = !joined && event["kind"] == "presence";
                if first { deadline = Instant::now() + heartbeat; }
                joined |= first;
                if joined { emit(event); }
                if !first { continue; }
            }
        }
        if joined {
            let typing = room.typing.is_some_and(|at| {
                disconnected.is_none_or(|last| at > last) && at.elapsed() < Duration::from_secs(3)
            });
            if typing || sent_typing {
                room.send(
                    &mut socket,
                    if typing {
                        "typing_start"
                    } else {
                        "typing_stop"
                    },
                )
                .await?;
            }
            sent_typing = typing;
        }
    }
}

pub async fn run(
    mut targets: Selection,
    credentials: impl Fn(&Site) -> Option<HeaderValue>,
    emit: impl Fn(Value),
) {
    let mut retry = Duration::from_secs(1);
    let mut disconnected = None;
    loop {
        let selected = targets.borrow_and_update().clone();
        let Some(mut room) = selected else {
            if targets.changed().await.is_err() {
                return;
            }
            retry = Duration::from_secs(1);
            continue;
        };
        // Profile activation may still be in progress when the UI opens a cached thread.
        let Some(cookie) = credentials(&room.site) else {
            tokio::select! {
                _ = sleep(Duration::from_secs(1)) => {},
                changed = targets.changed() => if changed.is_err() { return; }
            }
            continue;
        };
        let active = room.site.clone();
        let result = tokio::select! {
            result = timeout(HANDSHAKE, connect(&active, cookie.clone())) => result.ok().flatten(),
            changed = targets.wait_for(|r| r.as_ref().is_none_or(|r| r.site != active)) => {
                if changed.is_err() { return; }
                continue;
            },
        };
        if let Some((socket, heartbeat)) = result {
            // Use the latest selection after the handshake, even if it changed mid-connect.
            let Some(current) = targets.borrow_and_update().clone() else {
                continue;
            };
            let valid = || credentials(&active).as_ref() == Some(&cookie);
            if current.site != active || !valid() {
                continue;
            }
            room = current;
            retry = Duration::from_secs(1);
            listen(
                &mut targets,
                &mut room,
                socket,
                heartbeat,
                disconnected,
                valid,
                &emit,
            )
            .await;
        }
        disconnected = Some(Instant::now());
        emit(room.event("disconnect"));
        if targets
            .borrow()
            .as_ref()
            .is_none_or(|r| r.site != room.site)
        {
            continue;
        }
        tokio::select! {
            _ = sleep(retry) => retry = (retry * 2).min(Duration::from_secs(60)),
            changed = targets.wait_for(|r| r.as_ref().is_none_or(|r| r.site != room.site)) => if changed.is_err() { return; }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;
    use tokio_tungstenite::accept_async;

    async fn handshake(listener: &TcpListener) -> WebSocketStream<TcpStream> {
        let (tcp, _) = listener.accept().await.unwrap();
        let mut ws = accept_async(tcp).await.unwrap();
        ws.send(Message::text(
            r#"0{"pingInterval":25000,"pingTimeout":20000}"#,
        ))
        .await
        .unwrap();
        assert_eq!(next(&mut ws).await, "40/site.test,");
        ws.send(Message::text("40/site.test,{}")).await.unwrap();
        ws
    }

    async fn next(ws: &mut WebSocketStream<TcpStream>) -> String {
        ws.next()
            .await
            .unwrap()
            .unwrap()
            .into_text()
            .unwrap()
            .to_string()
    }

    #[tokio::test]
    async fn joins_before_typing_and_reconnects_without_replaying_keystrokes() {
        timeout(Duration::from_secs(8), async {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let origin = format!("http://{}", listener.local_addr().unwrap());
            let (live, rx) = Realtime::new();
            let (tx, mut events) = tokio::sync::mpsc::unbounded_channel();
            let task = tokio::spawn(run(rx, |_| Some(HeaderValue::from_static("sid=human")), move |ev| {
                tx.send(ev).unwrap();
            }));
            let select = |thread: &str, typing| live.update(origin.clone(), "me".into(), "site.test".into(),
                Some(thread.into()), thread.into(), typing).unwrap();

            select("a", true);
            let mut socket = handshake(&listener).await;
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:join_thread","a"]"#);
            socket.send(Message::text("2")).await.unwrap();
            assert_eq!(next(&mut socket).await, "3");
            socket.send(Message::text(r#"42/site.test,["mailclient:presence",{"thread_id":"a","viewers":["me","bob"]}]"#)).await.unwrap();
            assert_eq!(events.recv().await.unwrap()["viewers"], json!(["me","bob"]));
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:typing_start","a"]"#);
            select("b", false);
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:typing_stop","a"]"#);
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:leave_thread","a"]"#);
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:join_thread","b"]"#);
            // A delayed leave and a late typing event both belong to the previous selection.
            live.update(origin.clone(),"me".into(),"site.test".into(),None,"a".into(),false).unwrap();
            socket.send(Message::text(r#"42/site.test,["mailclient:typing",{"thread_id":"a","user":"bob","typing":true}]"#)).await.unwrap();
            let b = r#"42/site.test,["mailclient:presence",{"thread_id":"b","viewers":["me"]}]"#;
            socket.send(Message::text(b)).await.unwrap();
            assert_eq!(events.recv().await.unwrap()["session_id"], "b");
            select("b", true);
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:typing_start","b"]"#);
            drop(socket);
            assert_eq!(events.recv().await.unwrap()["kind"], "disconnect");
            let mut socket = handshake(&listener).await;
            assert_eq!(next(&mut socket).await, r#"42/site.test,["mailclient:join_thread","b"]"#);
            socket.send(Message::text(b)).await.unwrap();
            socket.send(Message::text("2")).await.unwrap();
            assert_eq!(next(&mut socket).await, "3");
            assert_eq!(events.recv().await.unwrap()["kind"], "presence");
            live.retain_profile(&origin, "me");
            live.retain_profile(&origin, "someone else");
            assert_eq!(events.recv().await.unwrap()["kind"], "disconnect");
            drop(live);
            task.await.unwrap();
        }).await.unwrap();
    }
}
