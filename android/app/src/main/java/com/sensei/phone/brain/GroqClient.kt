package com.sensei.phone.brain

/**
 * Groq — the phone's first choice, because it is the fastest one that answers.
 *
 * Groq's free plan gives roughly 1,000 requests and 200k tokens per day *per
 * model*, and its models answer in about a second — measured against this
 * project's key: `openai/gpt-oss-120b` 1.1s, `openai/gpt-oss-20b` 0.9s,
 * `qwen/qwen3.8-27b` 0.8s, all three returning a real tool call.
 *
 * All the transport lives in [OpenAiCompatClient]; this is only what makes Groq
 * Groq.
 */
class GroqClient(apiKey: String) : OpenAiCompatClient(
    providerName = "Groq",
    apiKey = apiKey,
    completionsUrl = "https://api.groq.com/openai/v1/chat/completions",
    fallbackModels = GROQ_MODELS,
)

// Only models measured to answer *and* tool-call with this project's key
// (2026-11-15). Groq retires models without notice, which is why a 404 drops
// the model instead of failing the turn:
//   llama-3.1-8b-instant, llama-3.3-70b-versatile -> 404 model_not_found
private val GROQ_MODELS = listOf(
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen/qwen3.8-27b",
)
