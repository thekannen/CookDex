// Services with an OpenAI-compatible API that the "OpenAI or compatible"
// provider can use as they are. Picking one fills in its address; "other"
// takes any OpenAI-compatible base address (LiteLLM, vLLM, LM Studio…).
export const AI_SERVICES = [
  { id: "openai", label: "OpenAI", baseUrl: "", keyUrl: "https://platform.openai.com/api-keys" },
  {
    id: "gemini",
    label: "Google Gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    keyUrl: "https://aistudio.google.com/apikey",
  },
  { id: "openrouter", label: "OpenRouter", baseUrl: "https://openrouter.ai/api/v1", keyUrl: "https://openrouter.ai/keys" },
  { id: "other", label: "Another OpenAI-compatible service", baseUrl: null, keyUrl: "" },
];

const OPENAI_DEFAULT = "https://api.openai.com/v1";

function clean(url) {
  return String(url || "").trim().replace(/\/+$/, "");
}

/** Which service an address belongs to; an empty address (or OpenAI's own) is OpenAI. */
export function serviceFor(baseUrl) {
  const url = clean(baseUrl);
  if (!url || url === OPENAI_DEFAULT) return AI_SERVICES[0];
  return AI_SERVICES.find((service) => service.baseUrl && clean(service.baseUrl) === url) || AI_SERVICES[AI_SERVICES.length - 1];
}
