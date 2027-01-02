export interface MouthShape {
  open: number;
  wide: number;
  round: number;
}

export interface VowelTimeline {
  version: 1;
  rate: number;
  vowels: 'aiueo';
  w: number[][];
  vol: number[];
  close?: number[];
}

export interface AnalyzeOptions {
  rate?: number;
  scale?: number;
  smooth?: number;
  lead?: number;
  vowels?: boolean;
}

export declare const DEFAULT_SCALE: number;
export declare const VOWEL_SHAPES: Record<'a' | 'i' | 'u' | 'e' | 'o', MouthShape>;

export declare class LipTrack {
  readonly duration: number;
  readonly rate: number;
  readonly lead: number;
  readonly open: Float32Array;
  readonly wide: Float32Array;
  readonly round: Float32Array;
  readonly closed: Uint8Array;
  constructor(tl: VowelTimeline, opt?: Pick<AnalyzeOptions, 'vowels' | 'smooth' | 'lead'>);
  at(t: number): MouthShape;
}

export declare function analyzeVowels(
  samples: ArrayLike<number>,
  sampleRate: number,
  options?: Pick<AnalyzeOptions, 'rate' | 'scale'>,
): VowelTimeline;

export declare function alignCloseMarks(
  text: string,
  timeline: Pick<VowelTimeline, 'w' | 'vol' | 'rate'>,
): number[];

export declare function analyzeLips(
  samples: ArrayLike<number>,
  sampleRate: number,
  text?: string,
  options?: AnalyzeOptions,
): LipTrack;
