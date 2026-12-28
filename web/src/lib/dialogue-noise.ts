export const languages = { zh: "中文", en: "英语", "ar-eg": "埃及阿语" };
export const noiseKinds = {
  same: "同性人声", opposite: "异性人声", "kitchen-sink": "厨房水槽流水", "vacuum-cleaner": "吸尘器",
};

export type NoisePlan = {
  kind: keyof typeof noiseKinds;
  language: keyof typeof languages | "";
  numbers: number[];
  snrDb: number;
};

export function validNoisePlan(value: unknown): value is NoisePlan {
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 4) return false;
  const {kind, language, numbers, snrDb} = value as NoisePlan;
  if (typeof kind !== "string" || !Object.hasOwn(noiseKinds, kind) || !Number.isFinite(snrDb) ||
      snrDb < -20 || snrDb > 40 || !Array.isArray(numbers) || numbers.length > 10 ||
      new Set(numbers).size !== numbers.length || numbers.some(n => !Number.isInteger(n) || n < 1 || n > 10)) return false;
  return kind === "same" || kind === "opposite"
    ? typeof language === "string" && Object.hasOwn(languages, language)
    : language === "" && !numbers.length;
}

export function describeNoise(plan: NoisePlan) {
  const mode = plan.numbers.length ? "编号 " + plan.numbers.join("、") : "按编号轮询";
  const label = plan.language ? languages[plan.language] + noiseKinds[plan.kind] + " · " + mode : noiseKinds[plan.kind];
  return label + " · " + plan.snrDb + " dB";
}

export function permitsNoise(plan: NoisePlan, name: string) {
  if (!validNoisePlan(plan)) return false;
  if (!plan.language) return name === plan.kind;
  const prefix = plan.language === "zh" ? "" : plan.language + "-";
  if (!name.startsWith(prefix)) return false;
  const match = /^(?:female|male)-speech(?:-(0[2-9]|10))?$/.exec(name.slice(prefix.length));
  return !!match && (!plan.numbers.length || plan.numbers.includes(Number(match[1] || 1)));
}
