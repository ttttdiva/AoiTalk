import { planNames, type Replacement } from './replacement';

self.onmessage = (e:MessageEvent<Replacement>) => {
  try { self.postMessage({rows:planNames(e.data)}); }
  catch (error) {
    self.postMessage({error:error instanceof SyntaxError ? '正規表現を確認してください。' :
      error instanceof Error && error.message === 'duplicate' ? '別の項目と名前が重複します。' : '変更後の名前を確認してください。'});
  }
};
