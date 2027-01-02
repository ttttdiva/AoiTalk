import { describe, expect, it } from 'vitest';

import { replyUsage, tokenCount } from './usage';

describe('replyUsage', () => {
  it('reads provider usage of API replies and times only the visible text', () => {
    const usage = replyUsage({ cache_usage: {
      input_tokens: 14174, output_tokens: 231, reasoning_tokens: 151,
      output_includes_reasoning: 1, duration_ms: 4405, ttft_ms: 3780,
    } });
    expect(usage).toMatchObject({ input: 14174, output: 231, reasoning: 151, reasoningIncluded: true });
    expect(usage.rate).toBeCloseTo(80 / 0.625);
  });

  it('keeps the local engine measurement', () => {
    expect(replyUsage({ generation_metrics: { tokens_per_second: 174.6, output_tokens: 900, prompt_tokens: 3000 } }))
      .toEqual({ input: 3000, output: 900, rate: 174.6 });
  });

  it('shows tokens without a speed when the reply was not streamed or a CLI gave no timing', () => {
    expect(replyUsage({ cache_usage: { input_tokens: 500, output_tokens: 40, duration_ms: 2000 } }))
      .toEqual({ input: 500, output: 40 });
    expect(replyUsage(undefined)).toEqual({});
  });

  it('keeps Gemini thoughts separate from the visible output', () => {
    const usage = replyUsage({ cache_usage: {
      input_tokens: 900, output_tokens: 80, reasoning_tokens: 151,
      cache_provider: 'gemini', duration_ms: 2000, ttft_ms: 1000,
    } });
    expect(usage).toMatchObject({ output: 80, reasoning: 151, reasoningIncluded: false });
    expect(usage.rate).toBeCloseTo(80);
  });

  it('abbreviates large counts', () => {
    expect(tokenCount(231)).toBe('231');
    expect(tokenCount(14174)).toBe('14.2k');
    expect(tokenCount(213000)).toBe('213k');
  });
});
