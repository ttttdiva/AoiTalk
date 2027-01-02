// 112 の2体目モデル（琴葉葵、リグなし）のページと、部屋（Web の親画面 / Android）の受け渡し。
// 表示・回転・拡大のみ。待機モーション・タッチ反応・台詞反応は持たない。
(() => {
  const nav = document.querySelector('nav');
  const embedded = window.parent !== window;
  // 部屋の中（Web の iframe / Android）では操作は41側のUIに統一し、このページの操作バーは出さない。
  if (embedded || window.AoiTouch) nav.style.display = 'none';
})();
