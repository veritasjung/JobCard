import { Sparkles } from "lucide-react";
import type { Step } from "../api";

/**
 * AI가 자동으로 나눈 단계 표시(검토 화면 전용, split_reason === "auto_split").
 *
 * 자동 분할은 원문의 앞 절 끝말을 지시형으로 바꿔 쓴다("상자를 접어서 넣으세요" → "상자를 접으세요" /
 * "상자를 넣으세요"). 맞는 문장이어도 사업주가 쓴 말과 다르므로, 사업주가 어느 문장을 기계가 고쳤는지 알고
 * 확인할 수 있게 표시한다. 문장을 고치거나 "확인했어요"를 누르면 표시가 사라진다(서버가 split_reason을 비운다).
 */
export default function AutoSplitNote({
  step,
  busy,
  onConfirm,
}: {
  step: Step;
  busy: boolean;
  onConfirm: () => Promise<void>;
}) {
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-violet-200 bg-violet-50 px-2 py-1.5"
         data-testid={`auto-split-${step.order}`}>
      <Sparkles size={12} className="shrink-0 text-violet-700" aria-hidden="true" />
      <p className="break-keep text-[12px] font-semibold text-violet-900">
        AI가 나눈 문장이에요 — 확인해 주세요.
      </p>
      <button type="button" onClick={() => onConfirm()} disabled={busy}
              aria-label={`${step.order}단계 AI가 나눈 문장 확인`}
              className="rounded border border-violet-300 bg-white px-2 py-0.5 text-[11px] font-medium text-violet-800 hover:bg-violet-100 disabled:opacity-50">
        확인했어요
      </button>
    </div>
  );
}
