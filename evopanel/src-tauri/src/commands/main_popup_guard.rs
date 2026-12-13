//! 主窗口弹窗拦截（Windows / WebView2）。
//!
//! 问题：侧栏「Agent 应用」把扩展页嵌在主 webview 的 `<iframe class="uiext-shell-frame">` 里。
//! 扩展里任何 `window.open()` / `<a target="_blank">`（门户二级菜单、导出、外链）
//! 都会触发主 webview 的 `NewWindowRequested`。主窗口没装 handler 时，
//! WebView2 走默认行为 → **弹到系统默认浏览器**。
//!
//! 对照：`browser_embed.rs` 的浏览器面板是独立 WebView2，用
//! `install_same_window_popup_takeover` 同窗接管。主窗口不能 `Navigate` 自己
//! （会把整个面板壳冲掉），必须把 URL 写回扩展 iframe。
//!
//! 修法：在主 webview 上装同步 `NewWindowRequested` handler ——
//!   - 一律 `SetHandled(true)`：绝不放行未托管弹窗；
//!   - 优先把 URL 写进当前 Agent 应用 iframe（同域优先，否则唯一/首个壳 iframe）；
//!   - 没有扩展壳时，真实外站再显式用系统浏览器打开。
//!
//! 注意：Tauri 的 `on_new_window(Deny)` 只是延迟回调，WebView2 的
//! "Web Viewer" 未托管宿主仍可能在事件 settle 时冒出来；所以必须注册**同步**
//! COM handler（与 `browser_cdp.rs` 同一套写法）。

#![cfg(target_os = "windows")]

use std::sync::atomic::{AtomicBool, Ordering};

use tauri::{AppHandle, Manager, WebviewWindow};
use webview2_com::{
    CoTaskMemPWSTR, ExecuteScriptCompletedHandler, NewWindowRequestedEventHandler,
};
use webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2;
use windows_core::PWSTR;

use crate::commands::browser_cdp_server::log_line;

/// 只装一次（主窗口重建时也复用同一套逻辑）。
static INSTALLED: AtomicBool = AtomicBool::new(false);

/// 主窗口 label。
const MAIN_LABEL: &str = "main";

/// 在主 webview 上装弹窗拦截。重复调用只生效一次。
pub fn install_main_window_popup_guard(app: &AppHandle) {
    if INSTALLED.swap(true, Ordering::SeqCst) {
        return;
    }
    let handle = app.clone();
    // 注意：不能把「重试循环」放在 run_on_main_thread 里。
    // with_webview 的回调也要 UI 线程派发 —— 回调里又等我们自己的 channel，
    // 两者都在 UI 线程 = 死锁。所以：UI 线程只做一次「派发」，
    // 真正等结果 + 重试放在这个后台线程上。
    let spawn_app = handle.clone();
    std::thread::Builder::new()
        .name("main-popup-guard".into())
        .spawn(move || {
            let mut delay_ms = 120u64;
            for _ in 0..12 {
                let (tx, rx) = std::sync::mpsc::channel::<bool>();
                let captured = spawn_app.clone();
                let tx2 = tx.clone();
                let dispatched = spawn_app.clone().run_on_main_thread(move || {
                    let Some(win) = captured.get_webview_window(MAIN_LABEL) else {
                        let _ = tx2.send(false);
                        return;
                    };
                    install_on_window(&win, tx2);
                });
                if dispatched.is_err() {
                    log_line("[main-popup-guard] run_on_main_thread rejected");
                }
                if rx
                    .recv_timeout(std::time::Duration::from_millis(1500))
                    .unwrap_or(false)
                {
                    return;
                }
                std::thread::sleep(std::time::Duration::from_millis(delay_ms));
                delay_ms = (delay_ms * 2).min(2000);
            }
            INSTALLED.store(false, Ordering::SeqCst);
            log_line("[main-popup-guard] retries exhausted: popup guard not installed");
        })
        .ok();
}

/// 真正装 handler（必须在主线程 / UI 线程）。结果通过 tx 回传。
fn install_on_window(win: &WebviewWindow, tx: std::sync::mpsc::Sender<bool>) {
    let captured = win.clone();
    let _ = win.clone().with_webview(move |platform| {
        let controller = platform.controller();
        match unsafe { controller.CoreWebView2() } {
            Ok(wv) => {
                let _ = tx.send(install_guard(&wv, &captured));
            }
            Err(e) => {
                log_line(&format!("[main-popup-guard] CoreWebView2 unavailable: {e}"));
                let _ = tx.send(false);
            }
        }
    });
}

/// 装 `NewWindowRequested` handler。成功返回 true。
fn install_guard(webview: &ICoreWebView2, win: &WebviewWindow) -> bool {
    let win = win.clone();
    let handler = NewWindowRequestedEventHandler::create(Box::new(move |sender, args| {
        let Some(args) = args else {
            return Ok(());
        };
        let mut uri_raw = PWSTR::null();
        let uri = if unsafe { args.Uri(&mut uri_raw) }.is_ok() {
            CoTaskMemPWSTR::from(uri_raw).to_string()
        } else {
            String::new()
        };

        // 一律 Handled：绝不让 WebView2 弹未托管宿主 / 默认外开。
        if let Err(e) = unsafe { args.SetHandled(true) } {
            log_line(&format!("[main-popup-guard] SetHandled failed: {e}"));
        }

        if uri.is_empty() || is_ephemeral_popup(&uri) {
            return Ok(());
        }

        log_line(&format!("[main-popup-guard] popup intercepted uri={uri}"));

        // Agent 应用壳：把 URL 写回 iframe，留在面板内（门户二级菜单常见 target=_blank）。
        if let Some(wv) = sender.as_ref() {
            dispatch_navigate_extension_iframe(wv, &win, &uri);
            return Ok(());
        }

        // 极端：拿不到 sender 时才退到系统浏览器。
        let _ = open_externally(&win, &uri);
        Ok(())
    }));

    let mut token = 0i64;
    match unsafe { webview.add_NewWindowRequested(&handler, &mut token) } {
        Ok(()) => {
            // handler 必须比 webview 活得久：故意 leak。
            std::mem::forget(handler);
            log_line(&format!(
                "[main-popup-guard] installed main window popup guard token={token}"
            ));
            true
        }
        Err(e) => {
            log_line(&format!("[main-popup-guard] add_NewWindowRequested failed: {e}"));
            INSTALLED.store(false, Ordering::SeqCst);
            false
        }
    }
}

/// about:blank / blob: / javascript: 等临时弹层：吞掉即可。
fn is_ephemeral_popup(uri: &str) -> bool {
    let s = uri.trim().to_ascii_lowercase();
    s.is_empty()
        || s == "about:blank"
        || s.starts_with("blob:")
        || s.starts_with("javascript:")
        || s.starts_with("data:")
}

/// 在主 webview 里把 URL 写进 Agent 应用 iframe；若没有壳再外开。
fn dispatch_navigate_extension_iframe(webview: &ICoreWebView2, win: &WebviewWindow, uri: &str) {
    let uri_json = serde_json::to_string(uri).unwrap_or_else(|_| "\"\"".into());
    // 返回 JSON 字符串：{ok:true} 或 {ok:false,reason:...}
    let js = format!(
        r#"(function(target){{
  try {{
    var frames = document.querySelectorAll('iframe.uiext-shell-frame');
    if (!frames || !frames.length) {{
      return JSON.stringify({{ok:false, reason:'no-uiext-frame'}});
    }}
    var pick = null;
    try {{
      var want = new URL(target, location.href);
      for (var i = 0; i < frames.length; i++) {{
        var src = frames[i].getAttribute('src') || '';
        if (!src) continue;
        try {{
          var have = new URL(src, location.href);
          if (have.origin === want.origin) {{ pick = frames[i]; break; }}
        }} catch (e) {{}}
      }}
    }} catch (e) {{}}
    if (!pick) pick = frames.length === 1 ? frames[0] : frames[0];
    pick.src = target;
    return JSON.stringify({{ok:true}});
  }} catch (e) {{
    return JSON.stringify({{ok:false, reason:String((e && e.message) || e)}});
  }}
}})({uri_json})"#
    );

    let win_for_cb = win.clone();
    let win_for_err = win.clone();
    let uri_owned = uri.to_string();
    let completed = ExecuteScriptCompletedHandler::create(Box::new(move |error_code, result| {
        let ok_nav = match error_code {
            Ok(()) => script_reported_ok(&result),
            Err(e) => {
                log_line(&format!(
                    "[main-popup-guard] ExecuteScript failed: {e}; fallback external"
                ));
                false
            }
        };
        if ok_nav {
            log_line(&format!(
                "[main-popup-guard] navigated uiext iframe in-place uri={uri_owned}"
            ));
        } else {
            log_line(&format!(
                "[main-popup-guard] no uiext iframe; open external uri={uri_owned}"
            ));
            let _ = open_externally(&win_for_cb, &uri_owned);
        }
        Ok(())
    }));

    let hstr = windows::core::HSTRING::from(js.as_str());
    let result = unsafe { webview.ExecuteScript(&hstr, &completed) };
    if let Err(e) = result {
        log_line(&format!(
            "[main-popup-guard] ExecuteScript dispatch failed: {e}; fallback external"
        ));
        let _ = open_externally(&win_for_err, uri);
        return;
    }
    // completion handler 持有逻辑；成功派发后 leak，避免 COM 回调时已 drop。
    std::mem::forget(completed);
}

fn script_reported_ok(raw: &str) -> bool {
    let text = raw.trim();
    if text.is_empty() {
        return false;
    }
    // ExecuteScript 结果是 JSON 编码的字符串值，可能带引号。
    let trimmed = text.trim_matches('"').replace("\\\"", "\"");
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(&trimmed) {
        return v.get("ok").and_then(|x| x.as_bool()).unwrap_or(false);
    }
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(text) {
        return v.get("ok").and_then(|x| x.as_bool()).unwrap_or(false);
    }
    trimmed.contains("\"ok\":true") || trimmed.contains("\"ok\": true")
}

/// 用系统默认浏览器打开外部 URL。
///
/// 不用 `tauri_plugin_shell::open`（已废弃，官方迁 tauri-plugin-opener，本仓没引）。
/// Windows 上 `cmd /c start "" <url>` 是打开默认浏览器的标准做法；
/// 走 shell 的原因：直接 StartProcess 会用 WebView2 自己再开一个 webview，
/// 那就变成「应用里又冒出一个浏览器窗口」了。
fn open_externally(_win: &WebviewWindow, uri: &str) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        // start 的第一个引号参数是窗口标题，必须给空串占位，否则带空格的路径会被吃掉。
        std::process::Command::new("cmd")
            .args(["/c", "start", "", uri])
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("open external link failed: {e}"))?;
        Ok(())
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = uri;
        Ok(())
    }
}
