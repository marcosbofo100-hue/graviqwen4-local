import { memo } from 'react';
import { Activity, Cpu, HardDrive, Layers } from 'lucide-react';
import type { Session, Telemetry } from '../types';

export interface EditorCursorInfo {
  line: number;
  col: number;
  selected: number;
}

interface TelemetryBarProps {
  telemetry: Telemetry | null;
  session: Session | null;
  currentContextTokens: number;
  wsConnected: boolean;
  editorCursor?: EditorCursorInfo | null;
}

export const TelemetryBar = memo(function TelemetryBar({
  telemetry,
  session,
  currentContextTokens,
  wsConnected,
  editorCursor = null,
}: TelemetryBarProps) {
  const vramUsedGb =
    telemetry?.vram_used_mib != null ? (telemetry.vram_used_mib / 1024).toFixed(2) : '--';
  const vramTotalGb =
    telemetry?.vram_total_mib != null ? (telemetry.vram_total_mib / 1024).toFixed(1) : '16.0';
  const vramPct =
    telemetry?.vram_used_mib && telemetry?.vram_total_mib
      ? Math.min(100, Math.round((telemetry.vram_used_mib / telemetry.vram_total_mib) * 100))
      : 0;
  // % de computo de la GPU: distingue memoria asignada (modelo residente de
  // Basalt ocupa VRAM aunque la GPU este inactiva) de GPU trabajando de verdad.
  const gpuUtilPct =
    telemetry?.gpu_utilization_pct != null ? ` · GPU ${telemetry.gpu_utilization_pct}%` : '';

  const ramUsed = telemetry ? telemetry.ram_used_gb.toFixed(1) : '--';
  const ramTotal = telemetry ? telemetry.ram_total_gb.toFixed(1) : '32.0';
  const ramAvail = telemetry ? telemetry.ram_available_gb.toFixed(1) : '--';
  const ramPct = telemetry
    ? Math.min(100, Math.round((telemetry.ram_used_gb / telemetry.ram_total_gb) * 100))
    : 0;

  const ctxLimit = telemetry?.ctx_size ?? 32768;
  const ctxUsed = currentContextTokens;
  const ctxPct = Math.min(100, Math.round((ctxUsed / Math.max(1, ctxLimit)) * 100));

  return (
    <footer className="telemetry-bar" aria-label="Telemetria del sistema">
      <div className="telemetry-items">
        <span className="telemetry-item">
          <Cpu size={12} style={{ color: 'var(--accent)' }} />
          <span title="VRAM asignada (incluye el modelo residente de Basalt) y % de computo de la GPU">
            VRAM {vramUsedGb}/{vramTotalGb} GB{gpuUtilPct}
          </span>
          <span className="meter">
            <span
              className={`meter-fill ${vramPct > 90 ? 'danger' : vramPct > 80 ? 'warn' : ''}`}
              style={{ width: `${vramPct}%` }}
            />
          </span>
        </span>

        <span className="telemetry-item">
          <HardDrive size={12} style={{ color: 'var(--emerald)' }} />
          <span>
            RAM {ramUsed}/{ramTotal} GB ({ramAvail} libre)
          </span>
          <span className="meter">
            <span
              className={`meter-fill ${
                telemetry && telemetry.ram_available_gb < 4.0 ? 'warn' : ''
              }`}
              style={{ width: `${ramPct}%` }}
            />
          </span>
        </span>

        <span className="telemetry-item">
          <Activity size={12} style={{ color: 'var(--amber)' }} />
          <span>
            {telemetry?.last_gen_tps != null ? `${telemetry.last_gen_tps} tok/s` : '-- tok/s'}
            {telemetry?.last_prompt_tps != null ? ` (prefill ${telemetry.last_prompt_tps})` : ''}
          </span>
        </span>

        <span
          className="telemetry-item"
          title={`Tokens acumulados en la sesion: ${(session?.total_prompt_tokens ?? 0).toLocaleString()}`}
        >
          <Layers size={12} style={{ color: 'var(--violet)' }} />
          <span>
            Ctx {ctxUsed.toLocaleString()}/{ctxLimit.toLocaleString()} ({ctxPct}%)
          </span>
        </span>
      </div>

      <div className="telemetry-items">
        {editorCursor && (
          <span
            className="telemetry-item"
            style={{ fontFamily: 'var(--font-mono)', color: 'var(--text-secondary)' }}
            title="Posicion del cursor en el editor activo"
          >
            <span>
              Ln {editorCursor.line}, Col {editorCursor.col}
              {editorCursor.selected > 0 ? ` (${editorCursor.selected} sel.)` : ''}
            </span>
          </span>
        )}
        {telemetry?.gpu_yield_state && telemetry.gpu_yield_state !== 'active' ? (
          <span
            className="telemetry-item"
            style={{ color: 'var(--amber)' }}
            title={`Cesion automatica de GPU activa${telemetry.gpu_yield_owner ? `: ${telemetry.gpu_yield_owner}` : ''}`}
          >
            <span className="pulse-dot" style={{ background: 'var(--amber)' }} />
            <span>
              {telemetry.gpu_yield_state === 'unloading'
                ? 'GPU: Liberando LLM...'
                : telemetry.gpu_yield_state === 'waiting_gpu'
                  ? 'GPU: Esperando fin CUDA...'
                  : telemetry.gpu_yield_state === 'reloading'
                    ? `GPU: Recargando LLM${telemetry.llm_load_percent != null ? ` (${telemetry.llm_load_percent}%)` : '...'}`
                    : `GPU: Cedida${telemetry.gpu_yield_owner ? ` (${telemetry.gpu_yield_owner.slice(0, 26)})` : ''}`}
            </span>
          </span>
        ) : telemetry?.llm_loading ? (
          <span className="telemetry-item" style={{ color: 'var(--amber)' }}>
            <span className="pulse-dot" style={{ background: 'var(--amber)' }} />
            <span>
              LLM: Cargando{telemetry.llm_load_percent != null ? ` ${telemetry.llm_load_percent}%` : '...'}
            </span>
          </span>
        ) : (
          telemetry?.llama_server_online && (
            <span
              className="telemetry-item"
              style={{ color: telemetry.llama_is_processing ? 'var(--amber)' : 'var(--text-muted)' }}
            >
              {telemetry.llama_is_processing && (
                <span className="pulse-dot" style={{ background: 'var(--amber)' }} />
              )}
              <span>{telemetry.llama_is_processing ? 'GPU: Generando' : 'GPU: Lista'}</span>
            </span>
          )
        )}
        {telemetry?.llm_engine === 'basalt' ? (
          <span
            className="telemetry-item"
            style={{ color: 'var(--text-muted)' }}
            title="Motor nativo NVIDIA Blackwell con expertos NVFP4 y drafter DFlash 2"
          >
            Basalt · {telemetry.drafter ?? 'DFlash 2'}
            {telemetry.vision_mode === 'dynamic' ? ' · Visión dinámica' : ''}
          </span>
        ) : (
          telemetry?.n_cpu_moe != null && (
            <span className="telemetry-item" style={{ color: 'var(--text-muted)' }}>
              ncmoe={telemetry.n_cpu_moe} · MTP {telemetry.mtp_enabled ? 'ON' : 'OFF'}
            </span>
          )
        )}
        <span
          className="telemetry-item"
          style={{ color: wsConnected ? 'var(--emerald)' : 'var(--text-muted)' }}
        >
          WS {wsConnected ? 'Conectado' : 'Sin sesion'}
        </span>
      </div>
    </footer>
  );
});
