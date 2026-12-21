/**
 * XtermTerminal – Real interactive PTY terminal using xterm.js + WebSocket.
 *
 * Features:
 *  - True ConPTY Windows shell (PowerShell / CMD) via WebSocket binary frames
 *  - Native PowerShell PSReadLine arrow history, Tab completion, Ctrl+C, TUIs
 *  - Ctrl+R interactive overlay searching unified User + Agent command history
 *  - Auto-fit via ResizeObserver and theme synchronization with IDE theme
 */

import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { Terminal, type ITheme } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import { SearchAddon } from '@xterm/addon-search';
import { WebLinksAddon } from '@xterm/addon-web-links';
import '@xterm/xterm/css/xterm.css';
import { buildTerminalWsUrl } from '../api';

export type TerminalShellType = 'powershell' | 'cmd';

interface XtermTerminalProps {
  projectId: string;
  sessionId?: string | null;
  shell?: TerminalShellType;
  cwd?: string;
  isVisible?: boolean;
  clearNonce?: number;
  /** Command history from agent run_command tool calls (used only for Ctrl+R search, never auto-executed) */
  agentHistory?: string[];
  onStatusChange?: (connected: boolean) => void;
}

function getXtermTheme(): ITheme {
  const themeName = document.documentElement.dataset.theme ?? 'antigravity';
  if (themeName === 'light') {
    return {
      background: '#ffffff',
      foreground: '#1e293b',
      cursor: '#2563eb',
      selectionBackground: 'rgba(37, 99, 235, 0.22)',
      black: '#0f172a',
      red: '#dc2626',
      green: '#16a34a',
      yellow: '#ca8a04',
      blue: '#2563eb',
      magenta: '#9333ea',
      cyan: '#0891b2',
      white: '#475569',
      brightBlack: '#64748b',
      brightRed: '#ef4444',
      brightGreen: '#22c55e',
      brightYellow: '#eab308',
      brightBlue: '#3b82f6',
      brightMagenta: '#a855f7',
      brightCyan: '#06b6d4',
      brightWhite: '#1e293b',
    };
  }
  if (themeName === 'monokai') {
    return {
      background: '#1e1f1c',
      foreground: '#f8f8f2',
      cursor: '#a6e22e',
      selectionBackground: 'rgba(166, 226, 46, 0.25)',
      black: '#272822',
      red: '#f92672',
      green: '#a6e22e',
      yellow: '#e6db74',
      blue: '#66d9ef',
      magenta: '#ae81ff',
      cyan: '#66d9ef',
      white: '#f8f8f2',
      brightBlack: '#75715e',
      brightRed: '#f92672',
      brightGreen: '#a6e22e',
      brightYellow: '#e6db74',
      brightBlue: '#66d9ef',
      brightMagenta: '#ae81ff',
      brightCyan: '#a1efe4',
      brightWhite: '#f8f8f0',
    };
  }
  return {
    background: themeName === 'midnight' ? '#090d16' : '#111318',
    foreground: '#e5e7eb',
    cursor: '#60a5fa',
    selectionBackground: 'rgba(59, 130, 246, 0.30)',
    black: '#1f2937',
    red: '#f87171',
    green: '#34d399',
    yellow: '#fbbf24',
    blue: '#60a5fa',
    magenta: '#c084fc',
    cyan: '#22d3ee',
    white: '#d1d5db',
    brightBlack: '#6b7280',
    brightRed: '#fca5a5',
    brightGreen: '#6ee7b7',
    brightYellow: '#fde68a',
    brightBlue: '#93c5fd',
    brightMagenta: '#d8b4fe',
    brightCyan: '#67e8f9',
    brightWhite: '#f9fafb',
  };
}

export const XtermTerminal = memo(function XtermTerminal({
  projectId,
  sessionId = null,
  shell = 'powershell',
  cwd = '.',
  isVisible = true,
  clearNonce = 0,
  agentHistory,
  onStatusChange,
}: XtermTerminalProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const onStatusChangeRef = useRef(onStatusChange);
  onStatusChangeRef.current = onStatusChange;

  const historyRef = useRef<string[]>([]);
  const typedLineRef = useRef<string>('');
  const [searchMode, setSearchMode] = useState(false);
  const searchModeRef = useRef(false);
  searchModeRef.current = searchMode;

  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<string[]>([]);
  const [searchIdx, setSearchIdx] = useState(0);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  // Merge agent run_command entries into Ctrl+R history without executing them
  useEffect(() => {
    if (!agentHistory || agentHistory.length === 0) return;
    for (const cmd of agentHistory) {
      const clean = cmd.trim();
      if (clean && !historyRef.current.includes(clean)) {
        historyRef.current.push(clean);
      }
    }
  }, [agentHistory]);

  const openSearch = useCallback(() => {
    setSearchMode(true);
    setSearchQuery('');
    setSearchResults([...historyRef.current].reverse().slice(0, 30));
    setSearchIdx(0);
    window.setTimeout(() => searchInputRef.current?.focus(), 20);
  }, []);

  const closeSearch = useCallback(() => {
    setSearchMode(false);
    setSearchQuery('');
    setSearchResults([]);
    termRef.current?.focus();
  }, []);

  const openSearchRef = useRef(openSearch);
  openSearchRef.current = openSearch;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    let disposed = false;
    let reconnectTimer: number | null = null;
    let reconnectAttempt = 0;
    const encoder = new TextEncoder();
    const decoder = new TextDecoder();

    const term = new Terminal({
      cursorBlink: true,
      cursorStyle: 'bar',
      fontSize: 12.5,
      lineHeight: 1.25,
      fontFamily: "var(--font-mono), 'Cascadia Code', 'Consolas', monospace",
      theme: getXtermTheme(),
      allowProposedApi: true,
      scrollback: 5000,
    });

    const fitAddon = new FitAddon();
    const searchAddon = new SearchAddon();
    const webLinksAddon = new WebLinksAddon();

    term.loadAddon(fitAddon);
    term.loadAddon(searchAddon);
    term.loadAddon(webLinksAddon);
    term.open(el);
    try {
      fitAddon.fit();
    } catch {
      // Container hidden initially
    }

    termRef.current = term;
    fitRef.current = fitAddon;

    function sendResize() {
      const ws = wsRef.current;
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      try {
        const dims = fitAddon.proposeDimensions();
        if (dims && dims.cols > 0 && dims.rows > 0) {
          ws.send(
            JSON.stringify({
              __pty__: true,
              action: 'resize',
              cols: dims.cols,
              rows: dims.rows,
            }),
          );
        }
      } catch {
        // Ignore fit read errors on hidden element
      }
    }

    function connect() {
      if (disposed) return;
      const url = buildTerminalWsUrl(projectId, shell, cwd, sessionId);
      const ws = new WebSocket(url);
      ws.binaryType = 'arraybuffer';
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed) {
          ws.close();
          return;
        }
        reconnectAttempt = 0;
        onStatusChangeRef.current?.(true);
      };

      ws.onmessage = (event) => {
        if (disposed) return;
        if (event.data instanceof ArrayBuffer) {
          term.write(new Uint8Array(event.data));
          return;
        }
        if (typeof event.data === 'string') {
          try {
            const msg = JSON.parse(event.data) as { type?: string; detail?: string };
            if (msg.type === 'pty_ready') {
              try {
                fitAddon.fit();
              } catch {
                // Ignore if hidden
              }
              sendResize();
              return;
            }
            if (msg.type === 'pty_exit') {
              term.writeln('\r\n\x1b[33m[Proceso terminado]\x1b[0m');
              return;
            }
            if (msg.type === 'error') {
              term.writeln(`\r\n\x1b[31mError PTY: ${msg.detail ?? 'desconocido'}\x1b[0m\r\n`);
              return;
            }
          } catch {
            term.write(decoder.decode(encoder.encode(event.data)));
          }
        }
      };

      ws.onclose = (ev) => {
        onStatusChangeRef.current?.(false);
        if (disposed) return;
        if (ev.code === 4004) {
          term.writeln('\r\n\x1b[33m● Proyecto no disponible para la terminal.\x1b[0m');
          return;
        }
        const delayMs = Math.min(30000, 3000 * Math.pow(2, Math.min(reconnectAttempt, 4)));
        reconnectAttempt += 1;
        const delaySec = Math.round(delayMs / 1000);
        term.writeln(`\r\n\x1b[33m● Terminal desconectada. Reconectando en ${delaySec}s...\x1b[0m`);
        reconnectTimer = window.setTimeout(connect, delayMs);
      };

      ws.onerror = () => {
        ws.close();
      };
    }

    connect();

    const dataSub = term.onData((data: string) => {
      if (data === '\x12') {
        openSearchRef.current();
        return;
      }
      if (searchModeRef.current) return;

      // Track user-submitted lines for Ctrl+R unified history
      if (data === '\r') {
        const line = typedLineRef.current.trim();
        if (line) {
          historyRef.current = [...historyRef.current.filter((h) => h !== line), line].slice(-200);
        }
        typedLineRef.current = '';
      } else if (data === '\x03') {
        typedLineRef.current = '';
      } else if (data === '\x7f') {
        typedLineRef.current = typedLineRef.current.slice(0, -1);
      } else if (data.length >= 1 && !data.startsWith('\x1b') && data >= ' ') {
        typedLineRef.current += data;
      }

      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(encoder.encode(data));
      }
    });

    let resizeRaf = 0;
    const resizeObserver = new ResizeObserver(() => {
      if (disposed || !el.offsetParent) return;
      if (resizeRaf) window.cancelAnimationFrame(resizeRaf);
      resizeRaf = window.requestAnimationFrame(() => {
        try {
          fitAddon.fit();
          sendResize();
        } catch {
          // Ignore fit errors during panel collapse
        }
      });
    });
    resizeObserver.observe(el);

    const themeObserver = new MutationObserver(() => {
      term.options.theme = getXtermTheme();
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme'],
    });

    return () => {
      disposed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (resizeRaf) window.cancelAnimationFrame(resizeRaf);
      dataSub.dispose();
      resizeObserver.disconnect();
      themeObserver.disconnect();
      const ws = wsRef.current;
      wsRef.current = null;
      if (ws) {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ __pty__: true, action: 'stop' }));
        }
        ws.close();
      }
      term.dispose();
      termRef.current = null;
      fitRef.current = null;
    };
  }, [projectId, sessionId, shell, cwd]);

  // Refit & focus when tab/panel becomes visible
  useEffect(() => {
    if (!isVisible) return;
    const id = window.requestAnimationFrame(() => {
      const fitAddon = fitRef.current;
      const ws = wsRef.current;
      if (!fitAddon) return;
      try {
        fitAddon.fit();
        const dims = fitAddon.proposeDimensions();
        if (dims && ws && ws.readyState === WebSocket.OPEN) {
          ws.send(
            JSON.stringify({
              __pty__: true,
              action: 'resize',
              cols: dims.cols,
              rows: dims.rows,
            }),
          );
        }
      } catch {
        // Ignore
      }
      termRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(id);
  }, [isVisible]);

  // Clear terminal buffer when clearNonce changes
  const prevClearNonceRef = useRef(clearNonce);
  useEffect(() => {
    if (clearNonce === prevClearNonceRef.current) return;
    prevClearNonceRef.current = clearNonce;
    termRef.current?.clear();
  }, [clearNonce]);

  const handleSearchInput = useCallback((value: string) => {
    setSearchQuery(value);
    const q = value.trim().toLowerCase();
    if (!q) {
      setSearchResults([...historyRef.current].reverse().slice(0, 30));
      setSearchIdx(0);
      return;
    }
    const matches = historyRef.current.filter((cmd) => cmd.toLowerCase().includes(q)).reverse();
    setSearchResults(matches);
    setSearchIdx(0);
  }, []);

  const selectSearchResult = useCallback(
    (cmd: string) => {
      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        // Clear current prompt line with Ctrl+U / Escape and insert command for review
        ws.send(new TextEncoder().encode(cmd));
      }
      closeSearch();
    },
    [closeSearch],
  );

  const handleSearchKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeSearch();
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSearchIdx((prev) => Math.min(prev + 1, Math.max(0, searchResults.length - 1)));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSearchIdx((prev) => Math.max(prev - 1, 0));
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (searchResults[searchIdx]) {
          selectSearchResult(searchResults[searchIdx]);
        }
      }
    },
    [searchResults, searchIdx, selectSearchResult, closeSearch],
  );

  return (
    <div className="xterm-wrapper">
      <div ref={containerRef} className="xterm-host" />

      {searchMode && (
        <div className="xterm-search-overlay" role="dialog" aria-label="Buscar en historial">
          <div className="xterm-search-header">
            <span className="xterm-search-label">Historial (Ctrl+R):</span>
            <input
              ref={searchInputRef}
              type="text"
              className="xterm-search-input"
              value={searchQuery}
              onChange={(e) => handleSearchInput(e.target.value)}
              onKeyDown={handleSearchKeyDown}
              placeholder="Escribe para filtrar comandos..."
            />
          </div>
          <div className="xterm-search-list">
            {searchResults.length === 0 ? (
              <div className="xterm-search-empty">Sin comandos coincidentes</div>
            ) : (
              searchResults.map((cmd, idx) => (
                <button
                  key={`${idx}-${cmd}`}
                  type="button"
                  className={`xterm-search-item ${idx === searchIdx ? 'active' : ''}`}
                  onClick={() => selectSearchResult(cmd)}
                >
                  {cmd}
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
});
