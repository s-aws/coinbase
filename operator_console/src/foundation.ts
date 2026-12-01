export const FOUNDATION_CAPABILITIES = [
  "Pinned build chain",
  "Generated protocol types",
  "Production asset delivery",
] as const;

export interface FoundationModel {
  readonly eyebrow: string;
  readonly title: string;
  readonly summary: string;
  readonly capabilities: readonly string[];
  readonly status: "foundation_ready";
}

export function createFoundationModel(): FoundationModel {
  return {
    eyebrow: "Operator Console · Stage 2B",
    title: "The delivery foundation is ready.",
    summary:
      "Trading workflows remain in the supported legacy pages until the later console stages are implemented and validated.",
    capabilities: FOUNDATION_CAPABILITIES,
    status: "foundation_ready",
  };
}
