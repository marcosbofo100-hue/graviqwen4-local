import { memo, useEffect, useState } from 'react';
import { Check, ChevronLeft, ChevronRight, HelpCircle, MessageSquare, Send, Sparkles } from 'lucide-react';
import type { PendingUserQuestion, QuestionAnswerPayload, QuestionSubmitPayload } from '../types';

interface AskQuestionCardProps {
  pendingQuestion: PendingUserQuestion | null;
  modelLabel?: string | null;
  onSubmit: (
    questionId: string,
    payload: QuestionSubmitPayload,
  ) => Promise<void>;
}

export const AskQuestionCard = memo(function AskQuestionCard({
  pendingQuestion,
  onSubmit,
  modelLabel = null,
}: AskQuestionCardProps) {
  const [currentIdx, setCurrentIdx] = useState(0);
  const [selectedByIdx, setSelectedByIdx] = useState<Record<number, string[]>>({});
  const [customOpenByIdx, setCustomOpenByIdx] = useState<Record<number, boolean>>({});
  const [customTextByIdx, setCustomTextByIdx] = useState<Record<number, string>>({});
  const [clarifyOpen, setClarifyOpen] = useState(false);
  const [clarifyText, setClarifyText] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setCurrentIdx(0);
    setSelectedByIdx({});
    setCustomOpenByIdx({});
    setCustomTextByIdx({});
    setClarifyOpen(false);
    setClarifyText('');
    setBusy(false);
  }, [pendingQuestion?.id]);

  if (!pendingQuestion || pendingQuestion.questions.length === 0) {
    return null;
  }

  const questions = pendingQuestion.questions;
  const total = questions.length;
  const qIdx = Math.min(currentIdx, total - 1);
  const q = questions[qIdx];
  const isLast = qIdx === total - 1;

  const isAnswered = (idx: number) => {
    const sel = selectedByIdx[idx] ?? [];
    const custom = (customTextByIdx[idx] ?? '').trim();
    return sel.length > 0 || custom.length > 0;
  };
  const currentAnswered = isAnswered(qIdx);

  function toggleOption(idx: number, opt: string, isMulti: boolean) {
    setSelectedByIdx((prev) => {
      const current = prev[idx] ?? [];
      if (!isMulti) {
        return { ...prev, [idx]: [opt] };
      }
      const exists = current.includes(opt);
      const next = exists ? current.filter((x) => x !== opt) : [...current, opt];
      return { ...prev, [idx]: next };
    });
    if (!isMulti) {
      setCustomOpenByIdx((prev) => ({ ...prev, [idx]: false }));
    }
  }

  function handleNext() {
    if (!currentAnswered || busy) return;
    if (isLast) {
      void handleSubmit();
      return;
    }
    setCurrentIdx((prev) => Math.min(prev + 1, total - 1));
  }

  function handlePrev() {
    if (busy) return;
    setCurrentIdx((prev) => Math.max(prev - 1, 0));
  }

  async function handleSubmit() {
    if (!pendingQuestion || busy) return;
    const allAnswered = questions.every((_, idx) => isAnswered(idx));
    if (!allAnswered) return;
    setBusy(true);
    try {
      const answers: QuestionAnswerPayload[] = questions.map((item, idx) => ({
        question: item.question,
        selected: selectedByIdx[idx] ?? [],
        custom_text: (customTextByIdx[idx] ?? '').trim(),
      }));
      await onSubmit(pendingQuestion.id, { cancelled: false, mode: 'answer', answers });
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmitClarification() {
    const trimmed = clarifyText.trim();
    if (!pendingQuestion || !trimmed || busy) return;
    setBusy(true);
    try {
      const partialAnswers: QuestionAnswerPayload[] = questions
        .map((item, idx) => ({
          question: item.question,
          selected: selectedByIdx[idx] ?? [],
          custom_text: (customTextByIdx[idx] ?? '').trim(),
        }))
        .filter((a) => a.selected.length > 0 || a.custom_text.length > 0);
      await onSubmit(pendingQuestion.id, {
        cancelled: false,
        mode: 'clarify',
        clarification_question: trimmed,
        answers: partialAnswers,
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleCancel() {
    if (!pendingQuestion || busy) return;
    setBusy(true);
    try {
      await onSubmit(pendingQuestion.id, { cancelled: true, answers: [] });
    } finally {
      setBusy(false);
    }
  }

  const selected = selectedByIdx[qIdx] ?? [];
  const customOpen = Boolean(customOpenByIdx[qIdx]);
  const customVal = customTextByIdx[qIdx] ?? '';

  return (
    <div
      className="floating-approval-dock"
      role="region"
      aria-label="Consulta interactiva del agente"
    >
      <div className="ask-question-card">
        <div className="ask-question-segbar" aria-hidden="true">
          {questions.map((_, idx) => (
            <span
              key={idx}
              className={`ask-question-seg ${
                idx < qIdx && isAnswered(idx)
                  ? 'done'
                  : idx === qIdx
                    ? 'active'
                    : ''
              }`}
            />
          ))}
        </div>

        <div className="floating-approval-header">
          <span className="floating-approval-title">
            <HelpCircle size={15} style={{ color: 'var(--accent)', flexShrink: 0 }} />
            <span>{modelLabel || 'El agente'} necesita confirmar antes de continuar</span>
          </span>
          <span className="pill" style={{ padding: '1px 7px', fontSize: '10.5px' }}>
            {qIdx + 1} / {total}
          </span>
        </div>

        <div className="ask-question-block">
          <div className="ask-question-prompt">
            <span>{q.question}</span>
            {q.is_multi_select && (
              <span className="ask-question-multi-badge">Selección múltiple</span>
            )}
          </div>

          <div className="ask-question-options ask-question-options-vertical">
            {q.options.map((opt) => {
              const isSelected = selected.includes(opt);
              const isRecommended = /^\((Recomendad[ao]|Recommended)\)/i.test(opt);
              return (
                <button
                  key={opt}
                  type="button"
                  className={`ask-option-btn ${isSelected ? 'selected' : ''} ${
                    isRecommended ? 'recommended' : ''
                  }`}
                  disabled={busy}
                  onClick={() => toggleOption(qIdx, opt, q.is_multi_select)}
                >
                  {isRecommended && <Sparkles size={11} className="ask-option-star" />}
                  <span>{opt}</span>
                </button>
              );
            })}

            <button
              type="button"
              className={`ask-option-btn other ${customOpen || customVal.trim() ? 'selected' : ''}`}
              disabled={busy}
              onClick={() => {
                setCustomOpenByIdx((prev) => ({ ...prev, [qIdx]: !prev[qIdx] }));
                if (!q.is_multi_select) {
                  setSelectedByIdx((prev) => ({ ...prev, [qIdx]: [] }));
                }
              }}
            >
              <span>Otra respuesta...</span>
            </button>
          </div>

          {customOpen && (
            <input
              type="text"
              className="ask-question-custom-input"
              value={customVal}
              onChange={(e) =>
                setCustomTextByIdx((prev) => ({ ...prev, [qIdx]: e.target.value }))
              }
              placeholder="Escribe tu indicacion, preferencia o pregunta..."
              autoFocus
              disabled={busy}
            />
          )}
        </div>

        {clarifyOpen && (
          <div className="ask-clarify-box">
            <div className="ask-clarify-hint">
              Pausa la ejecución: el modelo responderá tu duda con análisis y opciones antes de editar.
            </div>
            <div className="ask-clarify-row">
              <input
                type="text"
                className="ask-question-custom-input"
                value={clarifyText}
                onChange={(e) => setClarifyText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && clarifyText.trim() && !busy) {
                    e.preventDefault();
                    void handleSubmitClarification();
                  }
                }}
                placeholder="Ej. ¿Cuál conviene más para rendimiento o qué implicaciones tiene?"
                autoFocus
                disabled={busy}
              />
              <button
                type="button"
                className="btn-primary ask-clarify-send"
                disabled={!clarifyText.trim() || busy}
                onClick={() => void handleSubmitClarification()}
              >
                <Send size={12} />
                <span>Preguntar</span>
              </button>
            </div>
          </div>
        )}

        <div className="floating-approval-actions">
          <button
            type="button"
            className="btn-secondary"
            style={{ padding: '4px 10px', fontSize: '12px' }}
            disabled={busy || qIdx === 0}
            onClick={handlePrev}
          >
            <ChevronLeft size={13} />
            <span>Anterior</span>
          </button>
          <button
            type="button"
            className={`ask-question-clarify-toggle ${clarifyOpen ? 'active' : ''}`}
            disabled={busy}
            onClick={() => setClarifyOpen((prev) => !prev)}
            title="Hacer una contra-pregunta o pedir recomendación antes de decidir"
          >
            <MessageSquare size={12} />
            <span>Tengo una duda</span>
          </button>
          <button
            type="button"
            className="ask-question-skip"
            disabled={busy}
            onClick={() => void handleCancel()}
          >
            Omitir
          </button>
          <button
            type="button"
            className="btn-primary"
            style={{ padding: '4px 12px', fontSize: '12px' }}
            disabled={!currentAnswered || busy}
            onClick={handleNext}
          >
            {busy ? (
              <span>Enviando...</span>
            ) : isLast ? (
              <>
                <Check size={13} />
                <span>Enviar respuestas</span>
              </>
            ) : (
              <>
                <span>Siguiente</span>
                <ChevronRight size={13} />
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  );
});