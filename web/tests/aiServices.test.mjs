import test from "node:test";
import assert from "node:assert/strict";

import { AI_SERVICES, serviceFor } from "../src/pages/settings/aiServices.mjs";

test("an empty or OpenAI address is OpenAI", () => {
  assert.equal(serviceFor("").id, "openai");
  assert.equal(serviceFor("https://api.openai.com/v1/").id, "openai");
});

test("known services are recognised by their address", () => {
  assert.equal(serviceFor("https://generativelanguage.googleapis.com/v1beta/openai").id, "gemini");
  assert.equal(serviceFor("https://openrouter.ai/api/v1/").id, "openrouter");
});

test("any other address is another compatible service", () => {
  assert.equal(serviceFor("http://litellm:4000/v1").id, "other");
  assert.equal(AI_SERVICES.at(-1).baseUrl, null);
});

test("odd addresses and every preset map back sensibly", () => {
  assert.equal(serviceFor(null).id, "openai");
  assert.equal(serviceFor("  https://openrouter.ai/api/v1  ").id, "openrouter");
  for (const service of AI_SERVICES.filter((s) => s.baseUrl)) assert.equal(serviceFor(service.baseUrl).id, service.id);
});
