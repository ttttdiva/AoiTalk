import { describe, expect, it } from 'vitest';
import { designBody, validDesign } from './VoiceDesign';
import type { VoiceCharacter } from './DramaVoice';

describe('Voice Design', () => {
  it('preserves existing assets and unrelated settings when selecting a design', () => {
    const character = {id:'a', name:'A', slug:'a', is_enabled:true, character_type:'assistant',
      voice_parameters:{irodori_reference_assets:[{id:'ref'}], extra:'keep'}} as VoiceCharacter;
    const body=designBody(character,{voice_caption:'明るい声',style_caption:'元気',seed:42});
    expect(body.voice_engine).toBe('irodori_tts');
    expect(body.voice_parameters).toMatchObject({irodori_model:'v5-small',no_ref:true,seed:42,
      irodori_reference_assets:[{id:'ref'}],extra:'keep'});
  });
  it('limits the seed range, text and number of candidates',()=>{
    expect(validDesign('声','台詞','演技',10,8)).toBe(true);
    expect(validDesign('声','台詞','演技',2147483647,2)).toBe(false);
    expect(validDesign('声','台詞','演技',10,9)).toBe(false);
    expect(validDesign('声','台詞','演技',NaN,1)).toBe(false);
    expect(validDesign(' ','台詞','演技',10,1)).toBe(false);
  });
});
