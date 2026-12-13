pub mod commands;
mod models;
mod power;
mod tray;
mod utils;
mod voice_hotkey;

use commands::{
    app_server, assistant, backend, boot_cycle, browser_embed, browser_embed_bridge, config,
    cua_glow_overlay, cua_glow_ring, export_logs, gateway, logs, mcp_market, resource_manager, ui_extensions,
    update, voice_overlay, wake_kws,
};
/// Windows-only: expose WebView2 CDP commands directly to Python over HTTP invoke.
#[cfg(target_os = "windows")]
use commands::browser_cdp;
use tauri::{Manager, WindowEvent};

pub fn run() {
    let evoflow_home = commands::evoflow_dir();
    let hot_update_dir = evoflow_home
        .join(commands::PANEL_DATA_DIR_NAME)
        .join("web-update");

    // Note: tauri_plugin_single_instance is global by design (system-wide named
    // mutex). It's the wrong primitive when we want *per-profile* single
    // instance — i.e. installed client (profile=default) and dev client
    // (profile=dev) must coexist. Per-profile lock is enforced in
    // `commands::backend::ensure_backend_sidecar` via a file lock on
    // `<profile_dir>/sidecar.lock`; the Tauri window itself is left to spawn
    // freely. If a future flow genuinely needs a single shared window, gate
    // that on a separate env like `EVOFLOW_SHARE_WINDOW=1`.
    tauri::Builder::default()
        .manage(browser_embed::BrowserEmbedState::default())
        .manage(browser_embed_bridge::EmbedBridge::default())
        .manage(wake_kws::WakeKwsState::default())
        .manage(std::sync::Arc::new(
            browser_embed::BrowserCdpBroker::default(),
        ))
        .manage(std::sync::Arc::new(
            browser_embed::CdpBrokerState::default(),
        ))
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_notification::init())
        .on_window_event(|window, event| {
            // Moved：只打拖动标记，绝不贴位（WS_CHILD 跟父走；Moved 里
            // SetWindowPos 会重入拖动消息泵卡死整窗）。Resized：延迟兜底弹窗。
            // ScaleFactorChanged / Focused：DPI 切换、跨屏、从托盘/最小化恢复后重贴。
            if window.label() == "main" {
                match event {
                    WindowEvent::Moved(_) => {
                        commands::browser_embed::on_main_window_geometry(
                            &window.app_handle(),
                            false,
                        );
                    }
                    WindowEvent::Resized(_) => {
                        commands::browser_embed::on_main_window_geometry(
                            &window.app_handle(),
                            true,
                        );
                    }
                    WindowEvent::ScaleFactorChanged { .. } => {
                        commands::browser_embed::on_main_window_geometry(
                            &window.app_handle(),
                            true,
                        );
                    }
                    WindowEvent::Focused(true) => {
                        commands::browser_embed::on_main_window_focus_gained(
                            &window.app_handle(),
                        );
                    }
                    _ => {}
                }
            }
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() != "main" {
                    return;
                }
                // Product (release): hide to tray, keep Gateway hot for near-instant reopen.
                // Dev (debug): quit fully so isolated ports (8070/1521) are freed on restart.
                #[cfg(not(debug_assertions))]
                {
                    api.prevent_close();
                    let _ = window.hide();
                }
                #[cfg(debug_assertions)]
                {
                    let _ = api;
                    window.app_handle().exit(0);
                }
            }
        })
        .register_uri_scheme_protocol("tauri", move |ctx, request| {
            let looks_like_dev_hot_update = |path: &str, data: &[u8]| -> bool {
                if !path.ends_with(".html") {
                    return false;
                }
                let text = String::from_utf8_lossy(data).to_lowercase();
                text.contains("http://localhost")
                    || text.contains("https://localhost")
                    || text.contains("127.0.0.1:")
                    || text.contains("localhost:1420")
                    || text.contains("localhost:1421")
            };

            let uri_path = request.uri().path();
            let path = if uri_path == "/" || uri_path.is_empty() {
                "index.html"
            } else {
                uri_path.strip_prefix('/').unwrap_or(uri_path)
            };

            // 1. 优先检查热更新目录（evopanel）
            let update_file = hot_update_dir.join(path);
            if update_file.is_file() {
                if let Ok(data) = std::fs::read(&update_file) {
                    if looks_like_dev_hot_update(path, &data) {
                        // Ignore broken/dev hot-update artifacts that point to localhost.
                    } else {
                        return tauri::http::Response::builder()
                            .header(
                                tauri::http::header::CONTENT_TYPE,
                                update::mime_from_path(path),
                            )
                            .body(data)
                            .unwrap();
                    }
                }
            }

            // 2. 回退到内嵌资源
            if let Some(asset) = ctx.app_handle().asset_resolver().get(path.to_string()) {
                let builder = tauri::http::Response::builder()
                    .header(tauri::http::header::CONTENT_TYPE, &asset.mime_type);
                // Tauri 内嵌资源可能带 CSP header
                let builder = if let Some(csp) = asset.csp_header {
                    builder.header("Content-Security-Policy", csp)
                } else {
                    builder
                };
                builder.body(asset.bytes).unwrap()
            } else {
                tauri::http::Response::builder()
                    .status(tauri::http::StatusCode::NOT_FOUND)
                    .body(b"Not Found".to_vec())
                    .unwrap()
            }
        })
        .setup(|app| {
            // 浏览器 embed 看门狗：可见窗口偏离槽位即记 ANOMALY 并吸回（自愈+取证）。
            commands::browser_embed::start_embed_watchdog(app.handle().clone());
            // 主窗口弹窗拦截：右栏 Agent 应用（iframe）里的 window.open / target=_blank
            // 不再弹到系统浏览器。必须在 setup 早期装，且要等主窗口 webview 就绪。
            #[cfg(target_os = "windows")]
            {
                let guard_app = app.handle().clone();
                std::thread::Builder::new()
                    .name("main-popup-guard-boot".into())
                    .spawn(move || {
                        // 主窗口 webview 要等它真正创建；轮询一小会儿再装。
                        // 装的过程中自带退避重试（模块内部），这里只负责等窗口出现。
                        for _ in 0..40 {
                            if guard_app
                                .get_webview_window("main")
                                .map(|w| w.url().ok().is_some())
                                .unwrap_or(false)
                            {
                                commands::main_popup_guard::install_main_window_popup_guard(
                                    &guard_app,
                                );
                                // OOM sad tab → 宿主自动 Reload 一次（冷却内不连环刷）。
                                commands::main_oom_autoreload::install_main_window_oom_autoreload(
                                    &guard_app,
                                );
                                return;
                            }
                            std::thread::sleep(std::time::Duration::from_millis(250));
                        }
                        eprintln!("[main-popup-guard] main window not ready, skipping popup guard");
                    })
                    .map_err(|e| format!("启动 main-popup-guard 线程失败: {e}"))?;
            }
            #[cfg(desktop)]
            {
                app.handle()
                    .plugin(tauri_plugin_updater::Builder::new().build())
                    .map_err(|e| format!("初始化应用更新插件失败: {e}"))?;
            }
            commands::boot_cycle::init_boot_cycle();
            commands::boot_cycle::mark("desktop", "sidecar.ensure.begin", None);
            // 修复依据：setup 回调里同步 ensure_backend_sidecar 会把端口检查/kill/3s 端口等待
            // 与 800ms fast-path 就绪等待都压在窗口创建关键路径上（backend.rs 注释已确认会
            // 拖累 WebView 首帧）；改为后台线程旁路后窗口立即创建，后端就绪状态由前端既有的
            // /health 轮询与全局服务可用性 banner 暴露，拉起失败不再终止客户端启动（fail-open）。
            let sidecar_boot_handle = app.handle().clone();
            std::thread::Builder::new()
                .name("backend-sidecar-boot".into())
                .spawn(move || {
                    // Lock contention (stale install / another window) must not
                    // permanently strand the UI without a Gateway — retry until
                    // the profile lock is free or a non-lock error persists.
                    let mut attempt: u32 = 0;
                    loop {
                        match backend::ensure_backend_sidecar(&sidecar_boot_handle) {
                            Ok(()) => break,
                            Err(e) => {
                                attempt = attempt.saturating_add(1);
                                eprintln!("[boot] 启动内置后端失败 (attempt {attempt}): {e}");
                                let lock_busy = e.contains("已被另一") || e.contains("sidecar.lock");
                                if !lock_busy && attempt >= 5 {
                                    break;
                                }
                                let wait_secs = if lock_busy {
                                    3u64
                                } else {
                                    2u64.saturating_mul(attempt.min(5) as u64)
                                };
                                std::thread::sleep(std::time::Duration::from_secs(wait_secs));
                            }
                        }
                    }
                    commands::boot_cycle::mark("desktop", "sidecar.ensure.returned", None);
                })
                .map_err(|e| format!("启动内置后端线程失败: {e}"))?;

            // 日志保留：日切 14 天 + stream-compare 默认 3h + debug/ 3 天 + 全局磁盘配额兜底。
            // 启动先跑一次，之后每 30 分钟（匹配小时级 stream-compare 窗口）；失败仅日志。
            std::thread::Builder::new()
                .name("log-pruner".into())
                .spawn(|| {
                    use commands::log_files::{
                        debug_logs_dir, enforce_logs_disk_quota, prune_all_daily_logs,
                        prune_debug_logs_dir, prune_stream_compare_logs,
                        DEFAULT_EXPORT_LOOKBACK_DAYS,
                    };
                    use std::time::Duration;
                    let logs = commands::evoflow_dir().join("logs");
                    let stream_root = logs.join("stream-compare");
                    let debug_root = debug_logs_dir(&logs);
                    let tick = || {
                        match prune_all_daily_logs(&logs) {
                            Ok(removed) if removed > 0 => {
                                eprintln!("[log-pruner] 清理 {removed} 个过期日切日志")
                            }
                            Ok(_) => {}
                            Err(e) => eprintln!("[log-pruner] 日切清理失败: {e}"),
                        }
                        match prune_stream_compare_logs(&stream_root) {
                            Ok(removed) if removed > 0 => eprintln!(
                                "[log-pruner] 清理 {removed} 个过期 stream-compare run 目录"
                            ),
                            Ok(_) => {}
                            Err(e) => eprintln!("[log-pruner] stream-compare 清理失败: {e}"),
                        }
                        match prune_debug_logs_dir(&debug_root, DEFAULT_EXPORT_LOOKBACK_DAYS) {
                            Ok(removed) if removed > 0 => {
                                eprintln!("[log-pruner] 清理 {removed} 个过期 debug 日志项")
                            }
                            Ok(_) => {}
                            Err(e) => eprintln!("[log-pruner] debug 清理失败: {e}"),
                        }
                        // 全局配额 LRU 兜底：不管过期与否，总量超限就从最旧开始删。
                        match enforce_logs_disk_quota(&logs) {
                            Ok((removed, remaining, max)) if removed > 0 => eprintln!(
                                "[log-pruner] 磁盘配额清理 {removed} 个文件，logs 现 {}MB / 上限 {}MB",
                                remaining / (1024 * 1024),
                                max / (1024 * 1024)
                            ),
                            Ok(_) => {}
                            Err(e) => eprintln!("[log-pruner] 磁盘配额清理失败: {e}"),
                        }
                    };
                    tick();
                    loop {
                        std::thread::sleep(Duration::from_secs(30 * 60));
                        tick();
                    }
                })
                .map_err(|e| format!("启动 log-pruner 清理线程失败: {e}"))?;
            voice_hotkey::init_global_shortcut_plugin(app.handle())?;
            tray::setup_tray(app.handle())?;
            commands::boot_cycle::mark("desktop", "app.setup.done", None);

            // Start the WebView2 CDP HTTP bridge at boot so the agent can drive
            // the embedded browser *before* the user opens the panel. Without
            // this, the first `browser_cdp_command` would block on port-file
            // discovery and the agent's `open` action would 503. ZCode parity:
            // the host process owns the bridge; the renderer just shows the
            // webview when the panel mounts.
            #[cfg(target_os = "windows")]
            {
                fn log_boot(s: &str) {
                    let logs = commands::evoflow_dir().join("logs");
                    let line = format!(
                        "ts:{} {s}\n",
                        std::time::SystemTime::now()
                            .duration_since(std::time::UNIX_EPOCH)
                            .map(|d| d.as_secs())
                            .unwrap_or(0)
                    );
                    let _ = commands::log_files::append_daily_log_line(
                        &logs,
                        "browser-cdp-bridge",
                        &line,
                    );
                }
                log_boot("[boot] spawning browser-cdp-http-bridge thread");
                let bridge_app = app.handle().clone();
                match std::thread::Builder::new()
                    .name("browser-cdp-http-bridge".into())
                    .spawn(move || {
                        log_boot("[boot] thread entered");
                        let rt = match tokio::runtime::Builder::new_current_thread()
                            .enable_all()
                            .build()
                        {
                            Ok(rt) => rt,
                            Err(e) => {
                                eprintln!("[boot] build tokio runtime for CDP HTTP bridge failed: {e}");
                                log_boot(&format!("[boot] build tokio runtime failed: {e}"));
                                return;
                            }
                        };
                        rt.block_on(async move {
                            if let Err(e) =
                                commands::browser_cdp_server::ensure_http_server(bridge_app).await
                            {
                                eprintln!("[boot] start CDP HTTP bridge failed: {e}");
                                log_boot(&format!("[boot] ensure_http_server failed: {e}"));
                            } else {
                                log_boot("[boot] ensure_http_server returned Ok");
                            }
                        });
                    }) {
                    Ok(_) => {}
                    Err(e) => {
                        eprintln!("[boot] 启动 CDP HTTP 桥接线程失败: {e}");
                    }
                }
            }

            // 阻止系统进入睡眠状态，确保锁屏后客户端仍能正常运行
            power::prevent_system_sleep();

            // 调试构建且 evopanel.json developer.enableDevtools 未显式关时自动打开 DevTools
            #[cfg(debug_assertions)]
            {
                if commands::panel_developer_enable_devtools() {
                    if let Some(window) = app.get_webview_window("main") {
                        let _ = window.open_devtools();
                    }
                }
            }

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            // 配置
            config::read_evoflow_config,
            config::write_evoflow_config,
            config::read_mcp_config,
            config::write_mcp_config,
            config::write_env_file,
            config::list_backups,
            config::create_backup,
            config::restore_backup,
            config::delete_backup,
            config::check_panel_update,
            config::read_panel_config,
            config::write_panel_config,
            config::get_developer_ui_flags,
            config::test_proxy,
            backend::apply_workspace_settings,
            backend::reload_gateway,
            backend::reload_langgraph_runtime,
            backend::workspace_runtime_info,
            backend::get_gateway_base_url,
            backend::get_current_profile_id,
            backend::get_profile_info,
            backend::set_webview_zoom,
            // 网关代理
            gateway::gateway_proxy,
            gateway::gateway_proxy_stream,
            gateway::gateway_health,
            gateway::gateway_health_probe,
            // 桌面 app-server 管道（对话）
            app_server::app_server_ensure,
            app_server::app_server_request,
            app_server::app_server_notify,
            app_server::app_server_is_warm,
            // 日志
            logs::read_log_tail,
            logs::inspect_log,
            logs::search_log,
            logs::append_frontend_log,
            logs::append_plugin_control_log,
            logs::append_stream_compare_log,
            logs::append_right_stage_log,
            logs::append_chat_runtime_log,
            logs::append_chat_turn_lifecycle_log,
            boot_cycle::boot_cycle_mark,
            boot_cycle::boot_cycle_info,
            mcp_market::mcp_market_search,
            // 扩展工具
            // UI 扩展（嵌页面 + 可选侧车）
            ui_extensions::ui_extension_list,
            ui_extensions::ui_extension_install_manifest,
            ui_extensions::ui_extension_install_folder,
            ui_extensions::ui_extension_install_linked_path,
            ui_extensions::ui_extension_install_zip,
            ui_extensions::ui_extension_install_suite,
            ui_extensions::ui_extension_install_content_creator,
            ui_extensions::ui_extension_set_enabled,
            ui_extensions::ui_extension_rename,
            ui_extensions::ui_extension_uninstall,
            ui_extensions::ui_extension_reveal,
            ui_extensions::ui_extension_service_status,
            ui_extensions::ui_extension_service_start,
            ui_extensions::ui_extension_service_stop,
            ui_extensions::ui_extension_service_logs,
            // AI 助手工具
            assistant::assistant_exec,
            assistant::assistant_read_file,
            assistant::preview_stat_file,
            assistant::preview_read_file_range,
            assistant::assistant_write_file,
            assistant::assistant_list_dir,
            assistant::assistant_system_info,
            assistant::assistant_list_processes,
            assistant::assistant_check_port,
            assistant::assistant_web_search,
            assistant::assistant_fetch_url,
            // 数据目录 & 图片存储
            assistant::assistant_ensure_data_dir,
            assistant::assistant_save_image,
            assistant::assistant_load_image,
            assistant::assistant_delete_image,
            assistant::read_clipboard_text,
            assistant::read_clipboard_image,
            assistant::copy_image_to_clipboard,
            assistant::reveal_path_in_file_manager,
            // 浏览器（EvoPanel WebView2 — Python 通过 Tauri invoke 直接控制，无需 WS broker）
            #[cfg(target_os = "windows")]
            browser_cdp::browser_cdp_command,
            #[cfg(target_os = "windows")]
            browser_cdp::browser_cdp_http_port,
            #[cfg(target_os = "windows")]
            browser_cdp::browser_cdp_subscribe,
            #[cfg(target_os = "windows")]
            browser_cdp::browser_cdp_unsubscribe,
            #[cfg(target_os = "windows")]
            browser_cdp::browser_cdp_status,
            // 前端热更新
            update::check_frontend_update,
            update::download_frontend_update,
            update::rollback_frontend_update,
            update::get_update_status,
            voice_hotkey::sync_voice_hotkey,
            tray::set_tray_tooltip,
            tray::toggle_devtools,
            voice_overlay::voice_overlay_show,
            voice_overlay::voice_overlay_update_text,
            voice_overlay::voice_overlay_update_levels,
            voice_overlay::voice_overlay_processing,
            voice_overlay::voice_overlay_hide,
            voice_overlay::voice_overlay_set_complete,
            resource_manager::open_resource_manager,
            resource_manager::set_resource_usage_sampling_active,
            resource_manager::get_resource_usage_snapshot,
            export_logs::export_logs,
            cua_glow_overlay::cua_glow_overlay_show,
            cua_glow_overlay::cua_glow_overlay_hide,
            cua_glow_overlay::cua_glow_overlay_stop,
            cua_glow_overlay::cua_glow_overlay_step,
            cua_glow_ring::cua_glow_ring_show,
            cua_glow_ring::cua_glow_ring_hide,
            wake_kws::wake_kws_start,
            wake_kws::wake_kws_feed_pcm,
            wake_kws::wake_kws_pause,
            wake_kws::wake_kws_resume,
            wake_kws::wake_kws_stop,
            wake_kws::wake_kws_is_running,
            browser_embed::browser_embed_supported,
            browser_embed::browser_embed_exists,
            browser_embed::browser_embed_upsert,
            browser_embed::browser_embed_set_bounds,
            browser_embed::browser_embed_probe_coords,
            browser_embed::browser_embed_set_zoom,
            browser_embed::browser_embed_reload,
            browser_embed::browser_embed_park,
            browser_embed::browser_embed_close,
            browser_embed_bridge::browser_embed_bridge_response,
        ])
        .build(tauri::generate_context!())
        .expect("启动 EvoFlow 失败")
        .run(|_app, event| {
            if let tauri::RunEvent::Exit = event {
                ui_extensions::stop_all_ui_extension_services();
                // native-style: kill owned app-server child before Gateway sidecar.
                app_server::stop_app_server_child();
                let _ = backend::stop_backend_sidecar();
                power::restore_system_sleep();
            }
        });
}
