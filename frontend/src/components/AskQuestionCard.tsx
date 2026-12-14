import { memo, useEffect, useState } from 'react';
import { Check, HelpCircle, Sparkles, X } from 'lucide-react';
import type { PendingUserQuestion, QuestionAnswerPayload } from '../types';

interface AskQuestionCardProps {
  pendingQuestion: PendingUserQuestion | null;
  onSubmit: (
    questionId: string,
    payload: { cancelled?: boolean; answers: QuestionAnswerPayload[] },
  ) => Promise<void>;
}

export const AskQuestionCard = memo(function AskQuestionCard({
  pendingQuestion,
  onSubmit,
}: AskQuestionCardProps) {
  const [selectedByIdx, setSelectedByIdx] = useState<Record<number, string[]>>({});
  const [customOpenByIdx, setCustomOpenByIdx] = useState<Record<number, boolean>>({});
  const [customTextByIdx, setCustomTextByIdx] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setSelectedByIdx({});
    setCustomOpenByIdx({});
    setCustomTextByIdx({});
    setBusy(false);
  }, [pendingQuestion?.id]);

  if (!pendingQuestion || pendingQuestion.questions.length === 0) {
    return null;
  }

  const allAnswered = pendingQuestion.questions.every((_, idx) => {
    const sel = selectedByIdx[idx] ?? [];
    const custom = (customTextByIdx[idx] ?? '').trim();
    return sel.length > 0 || custom.length > 0;
  });

  function toggleOption(qIdx: number, opt: string, isMulti: boolean) {
    setSelectedByIdx((prev) => {
      const current = prev[qIdx] ?? [];
      if (!isMulti) {
        return { ...prev, [qIdx]: [opt] };
      }
      const exists = current.includes(opt);
      const next = exists ? current.filter((x) => x !== opt) : [...current, opt];
      return { ...prev, [qIdx]: next };
    });
    if (!isMulti) {
      setCustomOpenByIdx((prev) => ({ ...prev, [qIdx]: false }));
    }
  }

  async function handleSubmit() {
    if (!pendingQuestion || !allAnswered || busy) return;
    setBusy(true);
    try {
      const answers: QuestionAnswerPayload[] = pendingQuestion.questions.map((q, idx) => ({
        question: q.question,
        selected: selectedByIdx[idx] ?? [],
        custom_text: (customTextByIdx[idx] ?? '').trim(),
      }));
      await onSubmit(pendingQuestion.id, { cancelled: false, answers });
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

  return (
    <div
      className="floating-approval-dock"
      role="region"
      aria-label="Consulta interactiva del agente"
    >
      <div className="ask-question-card">
        <div className="floating-approval-header">
          <span className="floating-approval-title">
            <HelpCircle size={15} style={{ color: 'var(--accent)', flexShrink: 0 }} />
            <span>Qwen4 necesita confirmar antes de continuar</span>
          </span>
          <span className="pill" style={{ padding: '1px 7px', fontSize: '10.5px' }}>
            {pendingQuestion.questions.length}{' '}
            {pendingQuestion.questions.length === 1 ? 'pregunta' : 'preguntas'}
          </span>
        </div>

        <div className="ask-question-list">
          {pendingQuestion.questions.map((q, qIdx) => {
            const selected = selectedByIdx[qIdx] ?? [];
            const customOpen = Boolean(customOpenByIdx[qIdx]);
            const customVal = customTextByIdx[qIdx] ?? '';
            return (
              <div key={qIdx} className="ask-question-block">
                <div className="ask-question-prompt">
                  <span className="ask-question-num">{qIdx + 1}.</span>
                  <span>{q.question}</span>
                  {q.is_multi_select && (
                    <span className="ask-question-multi-badge">Selección múltiple</span>
                  )}
                </div>

                <div className="ask-question-options">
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
                    placeholder="Escribe tu indicacion o preferencia exacta..."
                    autoFocus
                    disabled={busy}
                  />
                )}
              </div>
            );
          })}
        </div>

        <div className="floating-approval-actions">
          <button
            type="button"
            className="btn-secondary"
            style={{ padding: '4px 10px', fontSize: '12px' }}
            disabled={busy}
            onClick={() => void handleCancel()}
          >
            <X size={13} />
            <span>Omitir</span>
          </button>
          <button
            type="button"
            className="btn-primary"
            style={{ padding: '4px 12px', fontSize: '12px' }}
            disabled={!allAnswered || busy}
            onClick={() => void handleSubmit()}
          >
            <Check size={13} />
            <span>{busy ? 'Enviando...' : 'Enviar respuestas'}</span>
          </button>
        </div>
      </div>
    </div>
  );
});
