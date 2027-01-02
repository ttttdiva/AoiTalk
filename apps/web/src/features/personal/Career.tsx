import { createSignal, For, Show } from 'solid-js';
import { ApiError } from '../../platform';
import { dateTime, Read } from '../../shell/Read';
import { Submit, field, ref, type Owner, type Schema } from './Owner';
import s from './personal.module.css';

const base = '/api/personal-career';
const versions = base + '/profile-versions';
const sources = base + '/sources';
const fields = {skills:'スキル・経験',preferences:'希望条件',constraints:'制約'};
type Revision = Schema['CareerProfileVersionOut'];

function Profile(props: {profile: Schema['CareerProfileFieldsOut']}) {
  return <dl class={s.profile}>
    <For each={Object.keys(fields) as (keyof typeof fields)[]}>{name => <>
      <dt>{fields[name]}</dt>
      <dd>{props.profile[name].join('、') || '未入力'}</dd>
    </>}</For>
  </dl>;
}

function Review(props: Owner & {version: Revision; refresh: () => void}) {
  const [context, setContext] = createSignal<Schema['CareerContextOut']>();
  return <div class={s.item}>
    <div class={s.row}>
      <h3>第{props.version.version}版</h3>
      <span class={s.badge}>{props.version.confirmed ? '本人確認済み' : '未確認'}</span>
      <span class={s.small}>{dateTime(props.version.recorded_at)}　{props.version.actor_kind === 'model' ? 'モデルの提案' : '本人入力'}</span>
    </div>
    <Profile profile={props.version.profile} />
    <p class={s.small}>資料　{props.version.source_refs.map(id => id.slice(-8)).join('、') || 'なし'}</p>
    <Show when={props.version.unconfirmed_claim_count > 0}>
      <p>未確認の記述 {props.version.unconfirmed_claim_count}件は利用対象外です。</p>
    </Show>
    <Show when={!props.version.confirmed} fallback={<>
      <Submit<Schema['CareerContextOut']> ctx={props.ctx} label="この版で利用できる情報を表示" secondary
        prepare={() => ({path:base + '/context',preview:true,data:{accepted_profile_ref:props.version.version_ref}})}
        done={data => setContext(data)} />
      <Show when={context()}>{data => <>
        <h3>利用対象の情報</h3>
        <Profile profile={data().profile} />
        <p class={s.small}>選択中の資料　{data().source_refs.map(id => id.slice(-8)).join('、') || 'なし'}</p>
        <Show when={data().needs_review.length}><p role="alert">要確認　{data().needs_review.join('、')}</p></Show>
      </>}</Show>
    </>}>
      <Submit ctx={props.ctx} done={props.refresh} label="この版を本人確認する" prepare={() => ({
        path:versions + '/' + ref(props.version.version_ref) + '/confirm',
        data:{confirmed_digest:props.version.confirmed_digest,owner_confirmed:true},
      })}>
        <label class={s.check}><input type="checkbox" required />この版の内容と資料を確認しました</label>
      </Submit>
    </Show>
  </div>;
}

function Sources(props: Owner) {
  return <Read<Schema['CareerAvailableSourcePage']> path={sources + '/available?limit=100'}>{(page,refresh) => <>
    <For each={page.sources} fallback={<p class={s.empty}>利用できる資料はありません。</p>}>{source =>
      <div class={s.entry}>
        <div><strong>{source.mime_type}</strong>　{source.byte_size.toLocaleString('ja-JP')} バイト
          <div class={s.small}>資料 {source.source_ref.slice(-8)}　{source.selected ? '選択中' : ''}</div>
        </div>
        <Submit ctx={props.ctx} secondary done={refresh}
          label={source.registered ? source.selected ? '選択を外す' : '選択する' : '資料を登録'}
          prepare={() => source.registered
            ? {path:sources + '/' + ref(source.source_ref) + '/selection', data:{selected:!source.selected}}
            : {path:sources, data:{source_ref:source.source_ref,source_sha256:source.source_sha256,
                mime_type:source.mime_type, byte_size:source.byte_size}}} />
      </div>
    }</For>
  </>}</Read>;
}

export function Career(props: Owner) {
  const [active, setActive] = createSignal('');
  const lines = (data:FormData,key:string) => field(data,key).split('\n').map(v => v.trim()).filter(Boolean);
  return <>
    <div class={s.switches} role="group" aria-label="職歴メニュー">
      <button aria-pressed={props.ctx.route.sub !== 'sources' ? 'true':'false'}
        onClick={() => props.ctx.navigate('personal','career')}>プロフィール</button>
      <button aria-pressed={props.ctx.route.sub === 'sources' ? 'true':'false'}
        onClick={() => props.ctx.navigate('personal','career','sources')}>資料の選択</button>
    </div>
    <Show when={props.ctx.route.sub !== 'sources'} fallback={<Sources ctx={props.ctx} />}>
      <Read<Schema['CareerProfileVersionPage']> path={versions + '?limit=50'}>{(page,refresh) => <>
        <Read<Schema['CareerSourcePage']> path={sources + '?limit=200'}>{list =>
          <Submit<Revision> ctx={props.ctx} label="新しい版を作成" prepare={data => {
            const profile = {skills:lines(data,'skills'),preferences:lines(data,'preferences'),constraints:lines(data,'constraints')};
            const source_refs = list.sources.filter(item => item.selected).map(item => item.source_ref);
            if (!Object.values(profile).some(items => items.length)) throw new ApiError(400,'職歴を1項目以上入力してください。');
            if (source_refs.length > 16) throw new ApiError(400,'資料は16件以内に絞ってください。');
            return {path:versions,data:{source_refs,profile}};
          }} done={version => { setActive(version.version_ref); refresh(); }}>
            <h2>職歴プロフィール</h2>
            <div class={s.columns}>
              <For each={Object.entries(fields)}>{([name,label]) =>
                <label>{label}<textarea name={name} placeholder="1行に1項目" rows={4} /></label>
              }</For>
            </div>
            <p class={s.small}>選択中の資料　{list.sources.filter(item => item.selected).map(item => item.source_ref.slice(-8)).join('、') || 'なし'}</p>
          </Submit>
        }</Read>
        <div class={s.row}>
          <h2>版の履歴</h2>
          <Show when={page.versions.length}>
            <select aria-label="確認する版" onChange={e => setActive(e.currentTarget.value)}>
              <For each={page.versions}>{item => <option selected={active() === item.version_ref} value={item.version_ref}>
                第{item.version}版　{item.confirmed ? '確認済み' : '未確認'}
              </option>}</For>
            </select>
          </Show>
        </div>
        <Show keyed when={page.versions.find(item => item.version_ref === active()) ?? page.versions[0]}
          fallback={<p class={s.empty}>保存された版はありません。</p>}>{version =>
          <Review version={version} ctx={props.ctx} refresh={refresh} />
        }</Show>
      </>}</Read>
    </Show>
  </>;
}
