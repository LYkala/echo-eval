export const evaluationLabels = {
  "dialogue-voice": "主对话",
  "sec-control": "秒控",
} as const;

export type EvaluationLabel = keyof typeof evaluationLabels;

export function isEvaluationLabel(value: unknown): value is EvaluationLabel {
  return typeof value === "string" && Object.hasOwn(evaluationLabels, value);
}
