/** Chat provider ids and the brand whose official logo they use. Shared with the isolated KT graph. */
const brands: Record<string, string> = {
  openai: 'openai', 'codex-cli': 'codex', codex: 'codex',
  // edition:personal begin personal-ai
  'gemini-web': 'gemini', 'claude-duet': 'claude', 'gpt-dots': 'openai', 'chatgpt-web': 'openai', 'grok-bot': 'grok', 'muse-remote': 'muse', muse: 'muse',
  // edition:personal end personal-ai
  // edition:personal begin free-team
  hiapi: 'hiapi',
  // edition:personal end free-team
  claudecode: 'claudecode', anthropic: 'claude', 'claude-cli': 'claudecode', 'claude-code': 'claudecode',
  antigravity: 'antigravity', gemini: 'gemini', 'gemini-free': 'gemini', google: 'gemini', 'antigravity-cli': 'antigravity',
  grok: 'grok', 'grok-cli': 'grok', xai: 'grok',
  openrouter: 'openrouter', deepinfra: 'deepinfra', deepseek: 'deepseek', kimi: 'kimi', moonshot: 'kimi', ollama: 'ollama',
  mistral: 'mistral', 'mistral-vibe': 'mistral', 'mistral-vibe-cli': 'mistral', 'opencode-free': 'opencode', 'opencode-go': 'opencode', 'opencode-free-cli': 'opencode',
  kilo: 'kilocode', blockrun: 'blockrun', ovh: 'ovh', groq: 'groq', zai: 'zai', cloudflare: 'cloudflare',
  'nvidia-nim': 'nvidia', 'vercel-gateway': 'vercel', 'vercel-credits': 'vercel', cohere: 'cohere', sglang: 'sglang',
  'local-llm': 'local', 'openai-compatible-local': 'local', 'routing-profile': 'aoitalk',
};

export function providerBrand(id: string): string | undefined {
  const key = id.trim().toLowerCase().replaceAll('_', '-');
  return Object.hasOwn(brands, key) ? brands[key] : undefined;
}
