"""mcp_toggle.py — McpToggleMixin (inherited by FastZipBrowser): the AI preference's visible controls and the embedded MCP server's start/stop from the window — the consent dialog, toggling the server (app/mcp_control.py), copying its client config, shutting it down at close. Moved verbatim from ffs-explorer.py (step 2l)."""
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QComboBox
from PySide6.QtWidgets import QDialog
from PySide6.QtWidgets import QFrame
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QVBoxLayout
from app_prefs import _load_prefs
from contextlib import closing
from db_utils import _open_results_db
from db_utils import load_case_setting
from db_utils import save_case_setting
from dialog_helpers import WARNING_STYLE
from dialog_helpers import button_row
from dialog_helpers import note_label


class McpToggleMixin:
    def _apply_ai_pref_visibility(self):
        """Show/hide the AI feature's own two actions per the global
        preference; turning it off in Preferences also stops any running
        server.

        REAL BUG fixed 2026-10-07, found via direct report ("i can only
        see file" in the menu bar) then confirmed with an actual
        screenshot of the running app: this used to hide the entire
        Tools MENU (`self._tools_menu.menuAction().setVisible(enabled)`)
        rather than just these two actions — correct back when Tools
        held only AI-related items (see the commit that added this
        method), but silently wrong the moment Timestamp Display, and
        now Import Bookmarks, joined the same menu: with AI access off
        (the default for a fresh install — `ai_enabled` defaults to
        False), the WHOLE Tools menu vanished, hiding those two
        unrelated features along with it. Toggling the two AI actions
        directly instead keeps Tools itself always visible."""
        enabled = _load_prefs().get('ai_enabled', False)
        self._mcp_act.setVisible(enabled)
        self._mcp_copy_act.setVisible(enabled)
        if not enabled:
            self._shutdown_mcp_server("AI access turned off in Preferences")

    def _mcp_consent_dialog(self, default_backend: str,
                            default_raw_content: bool) -> tuple[str, bool] | None:
        """Per-case consent + backend choice + raw-content opt-in.  Returns
        (backend, raw_content_enabled), or None if cancelled."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Enable AI Access for This Case?")
        dlg.setModal(True)
        dlg.setMinimumWidth(520)
        v = QVBoxLayout(dlg)
        text = QLabel(
            "This starts a local server (127.0.0.1 only, token-protected) "
            "giving a connected AI client <b>read-only</b> access to this "
            "case's processed data: parsed artifacts, search results, "
            "bookmarks, device info, research notes, and file metadata "
            "(paths and timestamps — never file contents).<br><br>"
            "Every access is logged to the case's run_log. The server stops "
            "when you disable it, load another archive, or close the app.")
        text.setWordWrap(True)
        v.addWidget(text)
        row = QHBoxLayout()
        row.addWidget(QLabel("Model backend for this case:"))
        combo = QComboBox()
        combo.addItem("Local model (LM Studio) — case data stays on this machine",
                      "local")
        combo.addItem("Claude (Anthropic cloud) — case data LEAVES this machine",
                      "claude")
        combo.setCurrentIndex(1 if default_backend == 'claude' else 0)
        row.addWidget(combo, 1)
        v.addLayout(row)
        cloud_note = note_label(
            "⚠ Cloud backend: anything the AI reads is transmitted to "
            "Anthropic's servers. Confirm this is permitted for this exhibit.",
            style=WARNING_STYLE)
        cloud_note.setVisible(default_backend == 'claude')
        combo.currentIndexChanged.connect(
            lambda i: cloud_note.setVisible(combo.currentData() == 'claude'))
        v.addWidget(cloud_note)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        v.addWidget(sep)
        raw_check = QCheckBox(
            "Also allow raw database content (schema + sample rows) — beyond "
            "the summary above")
        raw_check.setChecked(bool(default_raw_content))
        v.addWidget(raw_check)
        v.addWidget(note_label(
            "⚠ This is a bigger step than the read-only summary above: it "
            "lets the AI open any SQLite database anywhere in the archive "
            "(schema + up to 50 sample rows per query, read-only, never "
            "arbitrary SQL) — including undocumented app data with no "
            "parser yet. Only needed to have the AI draft a new "
            "artifact-parser script for review; leave off otherwise.",
            style=WARNING_STYLE))

        btns, _cancel_btn, _ok_btn = button_row(dlg, ok_text="Enable")
        v.addLayout(btns)
        if not dlg.exec():
            return None
        return combo.currentData(), raw_check.isChecked()

    def _toggle_mcp_server(self, checked: bool):
        """Menu handler: per-case, per-session consent gate for AI access.

        Off by default and never persisted as 'on'; only the backend choice
        (local vs claude) is remembered with the case.
        """
        if not checked:
            self._shutdown_mcp_server("disabled by user")
            return
        if not getattr(self, '_case_dir', None) or not self.folder_map:
            self._mcp_act.setChecked(False)
            QMessageBox.information(self, "AI Access",
                                    "Open and process a case first.")
            return
        # Defaults: this case's remembered choices, else the global one.
        default_backend = _load_prefs().get('ai_backend', 'local')
        default_raw_content = False
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                default_backend = load_case_setting(db, 'ai_backend',
                                                    default_backend)
                default_raw_content = load_case_setting(
                    db, 'raw_content_enabled', '0') == '1'
        except Exception:
            pass
        choice = self._mcp_consent_dialog(default_backend, default_raw_content)
        if choice is None:
            self._mcp_act.setChecked(False)
            return
        backend, raw_content_enabled = choice
        self._mcp_backend = backend
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                save_case_setting(db, 'ai_backend', backend)
                save_case_setting(db, 'raw_content_enabled',
                                  '1' if raw_content_enabled else '0')
        except Exception:
            pass
        try:
            from mcp_control import McpServerController
            from mcp_server import CaseContext
            if self._mcp_controller is None:
                self._mcp_controller = McpServerController()
            ctx = CaseContext(
                case_dir=self._case_dir,
                zip_path=self.zip_path or '',
                get_ui_metadata=lambda: self.full_metadata,
                get_folder_map=lambda: self.folder_map,
                get_folder_sizes=lambda: self._folder_sizes,
                get_guid_to_bundle=lambda: self.guid_to_bundle,
                get_header_types=lambda: self._header_type_overrides,
                adapter=getattr(self, '_adapter', None),
                raw_content_enabled=raw_content_enabled,
                read_bytes=lambda p: self._read_zip_bytes(p),
            )
            persist_dev = _load_prefs().get('ai_dev_persist_credentials', False)
            port, _token = self._mcp_controller.start(ctx, persist_dev=persist_dev)
        except ImportError:
            self._mcp_act.setChecked(False)
            QMessageBox.warning(self, "AI Access",
                                "The MCP server components (mcp/uvicorn) are "
                                "not available in this build.")
            return
        except Exception as exc:
            self._mcp_act.setChecked(False)
            QMessageBox.warning(self, "AI Access",
                                f"Could not start MCP server: {exc}")
            return
        self._mcp_copy_act.setEnabled(True)
        backend_label = ("local model" if self._mcp_backend == 'local'
                         else "Claude (cloud)")
        raw_label = " + raw DB content" if raw_content_enabled else ""
        dev_label = " [dev: persisted credentials]" if persist_dev else ""
        self.status_bar.showMessage(
            f"AI access ENABLED for {backend_label}{raw_label} — MCP server "
            f"on 127.0.0.1:{port} (read-only, all access logged){dev_label}")

    def _copy_mcp_config(self):
        """Clipboard payload matches the case's chosen backend: mcp.json for
        LM Studio, a `claude mcp add` command for Claude Code."""
        ctl = self._mcp_controller
        if ctl is None or not ctl.running:
            return
        if self._mcp_backend == 'claude':
            QApplication.clipboard().setText(
                f'claude mcp add --transport http ffs-explorer {ctl.url()} '
                f'--header "Authorization: Bearer {ctl.token}"')
            self.status_bar.showMessage(
                "Claude Code command copied — run it in a terminal, then "
                "start `claude` and use the ffs-explorer tools.")
        else:
            QApplication.clipboard().setText(ctl.config_snippet())
            self.status_bar.showMessage(
                "MCP config copied — paste into LM Studio's mcp.json "
                "(Program panel → Install → Edit mcp.json).")

    def _shutdown_mcp_server(self, reason: str = ""):
        """Stop the MCP server if running (user toggle, archive change,
        app close).  Safe to call unconditionally."""
        ctl = getattr(self, '_mcp_controller', None)
        if ctl is not None and ctl.running:
            ctl.stop()
            if reason:
                self.status_bar.showMessage(f"AI access disabled — {reason}")
        if hasattr(self, '_mcp_act'):
            self._mcp_act.setChecked(False)
            self._mcp_copy_act.setEnabled(False)
