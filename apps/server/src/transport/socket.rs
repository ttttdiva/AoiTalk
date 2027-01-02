use super::{Input, Output, Reader, Runtime, Scope, response_headers};
use axum::{
    extract::{
        WebSocketUpgrade,
        ws::{CloseFrame, Message, WebSocket},
    },
    http::{StatusCode, header},
    response::{IntoResponse, Response},
};
use std::time::Duration;
use tokio::{
    sync::{mpsc, watch},
    time::{self, MissedTickBehavior},
};

pub async fn upgrade(host: Runtime, scope: Scope, mut upgrade: WebSocketUpgrade) -> Response {
    let (tx, rx) = mpsc::channel(8);
    if tx.send(Input::Connect).await.is_err() {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    }
    let mut events = host.start(scope, Reader::Socket(rx), None);
    // Authentication and access checks finish before accepting an upgrade.
    let decision = time::timeout(Duration::from_secs(30), events.recv()).await;
    let headers = match decision {
        Ok(Some(Output::Accept(protocol, headers))) => {
            if let Some(subprotocol) = protocol {
                upgrade = upgrade.protocols([subprotocol])
            }
            let Ok(headers) = response_headers(headers) else {
                return StatusCode::INTERNAL_SERVER_ERROR.into_response();
            };
            headers
        }
        Ok(Some(Output::Close(_, _))) => return StatusCode::FORBIDDEN.into_response(),
        Err(_) => return StatusCode::GATEWAY_TIMEOUT.into_response(),
        _ => return StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    };
    let mut response = upgrade
        .max_message_size(16 * 1024 * 1024)
        .on_upgrade(move |socket| forward(socket, tx, events, host.closing));
    for (name, value) in &headers {
        if matches!(*name, header::SET_COOKIE | header::CACHE_CONTROL) {
            response.headers_mut().append(name, value.clone());
        }
    }
    response
}

async fn forward(
    mut socket: WebSocket,
    input: mpsc::Sender<Input>,
    mut events: mpsc::Receiver<Output>,
    mut closing: watch::Receiver<bool>,
) {
    let mut heartbeat = time::interval(Duration::from_secs(30));
    heartbeat.set_missed_tick_behavior(MissedTickBehavior::Delay);
    heartbeat.tick().await;
    let mut pong_deadline = None;
    let (code, reason) = loop {
        if *closing.borrow() {
            break (1001, "shutdown".to_owned());
        }
        tokio::select! {
            _=closing.changed()=>break (1001,"shutdown".to_owned()),
            _=heartbeat.tick()=>{
                if socket.send(Message::Ping(Default::default())).await.is_err(){return}
                pong_deadline=Some(time::Instant::now()+Duration::from_secs(10));
            }
            _=async {if let Some(at)=pong_deadline{time::sleep_until(at).await}}, if pong_deadline.is_some()=>break (1001,"timeout".to_owned()),
            outgoing=events.recv()=>{
                let frame=match outgoing{
                    Some(Output::Text(text))=>Message::Text(text.into()),
                    Some(Output::Binary(data))=>Message::Binary(data),
                    Some(Output::Close(code,reason))=>break (code,reason),
                    None=>break (1000,String::new()),
                    _=>break (1011,String::new()),
                };
                if !matches!(time::timeout(Duration::from_secs(30),socket.send(frame)).await,Ok(Ok(()))){return}
            }
            incoming=socket.recv()=>{
                let frame=match incoming{
                    Some(Ok(Message::Text(text)))=>Input::Text(text.to_string()),
                    Some(Ok(Message::Binary(data)))=>Input::Binary(data),
                    Some(Ok(Message::Close(Some(close))))=>break (close.code,close.reason.to_string()),
                    Some(Ok(Message::Close(None)))=>break (1000,String::new()),
                    Some(Ok(Message::Pong(_)))=>{pong_deadline=None;continue},
                    Some(Ok(Message::Ping(_)))=>continue,
                    _=>return,
                };
                // A stalled consumer must not block pongs or hold an unbounded queue.
                if !matches!(time::timeout(Duration::from_secs(10),input.send(frame)).await,Ok(Ok(()))){
                    break (1013,"busy".to_owned())
                }
            }
        }
    };
    let _ = input.try_send(Input::Close(code, reason.clone()));
    drop(input);
    let _ = time::timeout(
        Duration::from_secs(2),
        socket.send(Message::Close(Some(CloseFrame {
            code,
            reason: reason.into(),
        }))),
    )
    .await;
}
