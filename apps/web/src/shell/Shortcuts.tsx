import { createMemo, createSignal, For, Show } from 'solid-js';
import { railTitle, shortcutFor, type NavItem } from './routes';
import { Dialog } from './Tools';
import { persona } from './persona';
import css from './shell.module.css';

type Shortcut = readonly [string,string];
type Section = readonly [string,readonly Shortcut[]];

export function shortcuts(links:readonly NavItem[], jobs:boolean, admin:boolean): Section[] {
  const navigation: Shortcut[] = links.flatMap(item => shortcutFor(item) ? [['Alt+'+shortcutFor(item),railTitle(item)] as const] : []);
  return [
    ['ページ移動',[['Ctrl+H','Today'],...navigation]],
    ['共通',[
      ['Ctrl+B','共通メニューを開閉'],['Ctrl+K','検索と移動を開く'],['Ctrl+P','最近のDocsやページ名・別名・IDから開く（ファイル以外）'],
      ['Alt+Shift+S','スペースを選択'],['Alt+Shift+P','プロジェクトを選択'],['Alt+Shift+1~9','スペースを番号で選択'],
      ['Alt+P','メモ帳を開閉'],['Ctrl+Shift+H','Todayを開く'],['Alt+T','タスクを作成'],
      ['Ctrl+Alt+D','今日のメモに追記'],['Ctrl+Alt+I','クリップ取り込みを開く'],
      ...(jobs ? [['Alt+Shift+D','AoiDotsを開閉'] as const, ['Alt+Shift+F','画面を直す'] as const] : []),
      ...(admin ? [['Alt+Shift+R','管理サーバーを再起動'] as const] : []),
      ['?','ショートカット一覧を開く'],['Esc','ダイアログを閉じる'],
    ]],
    ['Apps',[['↑ / ↓','棚の前後の項目へ移動'],['Home / End','棚の先頭・末尾へ移動'],['Enter','選んだ項目を開く']]],
    ['入力欄とファイル以外',[
      ['T','タスクを作成'],['L','タスク一覧'],['C','カレンダー'],['P','メモ帳'],['S','本人のタイマーを停止'],
    ]],
    ['チャット',[
      ['Ctrl+Shift+O','新しい会話'],['Ctrl+J','入力欄に移動'],['Ctrl+F','会話・資料検索'],
      ['Ctrl+M','動作モードを選択'],['Ctrl+.','ツールを開く'],['Ctrl+Shift+M',(persona.available ? persona.noun + '・' : '') + 'プロバイダー・モデル・推論の強さを選択'],
      ['Ctrl+Shift+P','プロジェクトの文脈を切り替える'],['Ctrl+Shift+F','Web検索を切り替える'],
      ['Enter','送信・送信予約'],['Shift+Enter','改行'],['Ctrl+Enter','生成中に追加指示'],
    ]],
    ['タスク',[
      ['Ctrl+J','一覧の先頭に移動'],['Ctrl+F','タスクを検索'],['↑ / ↓','前後の行へ移動'],
      ['← / →','子タスクを閉じる・展開する'],['Home / End','先頭・末尾へ移動'],
      ['Shift+↑ / ↓','行の範囲を指定'],['Ctrl+Space','フォーカス中の行または範囲を選択'],
      ['Enter','詳細を開く'],['Alt+S','フォーカス中のタスクの計測を開始'],
      ['Ctrl+C / Ctrl+X','タスクをコピー・切り取り'],['Ctrl+V','フォーカス行の直後に貼り付け'],
      ['Ctrl+Z','直前の操作を取り消す'],['Delete','削除の確認'],['Ctrl+Shift+←/→','案件を切り替える'],['Shift+F10','行メニュー'],['/','コマンドを開く'],
    ]],
    ['カレンダー・作業レポート',[
      ['← / →','月・週を移動（日付セルでは日移動）'],['Enter / Space','週間の作業記録を編集'],
      ['Shift+F10','記録メニュー'],['E / O / U / D','記録メニューで編集・タスク詳細・複製・削除確認'],['Esc','操作を取り消す'],
    ]],
    ['ファイル',[
      ['Shift+F5','現在の一覧を更新'],['Alt+↑','上の階層へ移動'],['Alt+← / Backspace / Alt+Backspace','戻る'],
      ['Alt+→','進む'],['Ctrl+Alt+H','現在の保存先のホームへ移動'],['Ctrl+←/→','プロジェクトと個人のファイルを切り替える'],
      ['Ctrl+↑ / ↓','選択を変えずにフォーカスを上下移動'],
      ['Enter','フォーカス中の項目を開く'],['Ctrl+Space','選択を切り替える'],['Esc','選択だけを解除、または一覧に戻る'],
      [': / ;','サムネイル・リスト表示'],['F8 / F9','名前順・更新日時順'],
      ['Ctrl+S','名前の即席フィルターを開閉'],['Ctrl+F / F3','名前・本文の検索／名前の置換'],
      ['Ctrl+J','入力した名前の次の一致へ移動'],['Ctrl+N / F7','新規フォルダ'],
      ['Ctrl+Shift+N / Shift+F7','新規テキストファイル'],['F2','名前を変更'],['Delete','選択項目の削除を確認'],
      ['Ctrl+C / Ctrl+X','コピー・切り取り'],['Ctrl+V','貼り付け'],['Ctrl+P / Ctrl+Shift+P','パス・名前をコピー'],
      ['Ctrl+Z','直前の取り消せる操作を元に戻す'],['Ctrl+Y / Ctrl+Shift+Z','移動・名前変更をやり直す'],
      ['Ctrl+I / Ctrl+U','圧縮・展開'],['Ctrl+Shift+L / Shift+Enter','ダウンロード'],
      ['Ctrl+D','現在のフォルダをブックマークへ登録'],['Ctrl+Shift+D','ファイルをランチャーへ登録'],
      ['Alt+Q / Alt+E','ブックマーク・ランチャーを開く'],['Alt+A','ブックマークをすばやく開く'],
      ['Alt+J','ランチャー項目の親フォルダへ'],['Shift+↑ / ↓','サイドバーの項目を並び替え'],['D','ブックマークの右クリックメニューで登録解除を確認'],
    ]],
    ['Docs',[
      ['Ctrl+Shift+D','今日のページへ移動'],['Alt+↑','親へ移動'],['Alt+← / Alt+→','移動履歴を戻る・進む'],
      ['Ctrl+Alt+← / →','日付を移動'],['Tab / Shift+Tab','段落の階層を下げる・上げる'],
      ['Ctrl+Alt+↑ / ↓','段落を上下に移動'],['Ctrl+F / Ctrl+R','ページ内検索・置換'],
      ['Ctrl+B / Ctrl+I','太字・斜体'],['Ctrl+Shift+K','参照の挿入'],['Ctrl+S','段落を保存'],
    ]],
    ['ファイルの本文編集',[
      ['Ctrl+F','検索・置換'],['Ctrl+S','変更を保存'],
      ['Ctrl+Z / Ctrl+Y','元に戻す・やり直す'],['Ctrl+Space','補完候補を開く'],['Ctrl+Shift+V','Markdownのプレビューを切り替える'],
    ]],
    ['スニペット（チャット・メモ帳・ファイル）',[
      ['↑ / ↓','入力した呼び出し名の候補を移動'],['Tab / Enter','選択した候補を挿入'],['Esc','候補を閉じる'],
    ]],
    ['設定検索',[
      ['↑ / ↓','候補を移動'],['Enter','選択した設定を開く'],['Esc','検索を解除'],
    ]],
    ...(jobs ? [['AoiDots',[
      ['Tab / Enter','/lean の候補を確定'],['Esc','候補を閉じる'],['Enter / Ctrl+Enter','送信'],['Shift+Enter','改行'],
    ]] as Section] : []),
    ['本文編集（Docs・ファイル）',[
      ['↑ / ↓','同じ文字位置に移動'],['Alt+↑ / ↓ / ← / →','カーソルを追加'],['Alt+ドラッグ','矩形選択'],
      ['Ctrl+L','行を選択'],['Ctrl+D','次の一致箇所も選択'],
    ]],
    ['Markdown入力',[
      ['Ctrl+Shift+]','見出しの # を増やす'],['Ctrl+Shift+[','見出しの # を減らす'],
    ]],
  ];
}

export default function Shortcuts(props:{links:NavItem[];jobs:boolean;admin:boolean;close:()=>void}) {
  const [query,setQuery] = createSignal('');
  const sections = createMemo(() => {
    const term = query().normalize('NFKC').toLowerCase().replaceAll(' ','');
    return shortcuts(props.links,props.jobs,props.admin).flatMap(([name,items]) => {
      const found = items.filter(([keys,action]) => (name+keys+action)
        .normalize('NFKC').toLowerCase().replaceAll(' ','').includes(term));
      return found.length ? [{name,found}] : [];
    });
  });
  return <Dialog name="ショートカット一覧" close={props.close}>
    <div class={css.find}><input type="search" aria-label="キーや操作を検索" placeholder="Ctrl+J、ブックマーク、見出し…"
      onKeyDown={e => {
        if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
          e.preventDefault();
          props.close();
        }
      }}
      onInput={e=>setQuery(e.currentTarget.value)}/></div>
    <div class={css.keyList}>
      <Show when={!sections().length}><p>一致する操作はありません。</p></Show>
      <For each={sections()}>{section => <section>
        <h3>{section.name}</h3>
        <dl><For each={section.found}>{([keys,action]) => <>
          <dt><kbd>{keys}</kbd></dt><dd>{action}</dd>
        </>}</For></dl>
      </section>}</For>
    </div>
  </Dialog>;
}
