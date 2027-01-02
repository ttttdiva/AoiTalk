// The first word after the emoji is its accessible name. Other words are search aliases.
const categories: Record<string, string> = {
  '表情': `😀 笑顔 えがお にこにこ smile grin
😃 にっこり えがお smile
😄 大笑い おおわらい happy smile
😁 にやり えがお grin
😆 笑う わらう laugh happy
😅 冷や汗 ひやあせ sweat
😂 うれし泣き わらい 涙 なみだ 笑 laugh lol joy tears
🤣 爆笑 ばくしょう わらい rofl laugh
😊 照れ笑い てれ えがお smile blush
😇 天使 てんし angel
🙂 微笑み ほほえみ smile
🙃 逆さま さかさま upside down
😉 ウインク ういんく wink
😌 ほっとした 安心 あんしん relieved
😍 目がハート はーと 好き すき love heart eyes
🥰 大好き だいすき はーと love hearts
😘 投げキッス きす kiss
😋 おいしい yummy
😜 あっかんべー tongue
🤪 おどける crazy
🤗 ハグ はぐ hug
🤭 くすくす giggle
🫢 びっくり surprise
🫡 敬礼 けいれい 了解 りょうかい salute
🤔 考え中 かんがえる うーん thinking
🫠 溶ける とける melt
🤫 しーっ 静か しずか quiet shush
🤨 疑問 ぎもん skeptical
😐 真顔 まがお neutral
😑 無表情 むひょうじょう expressionless
😶 無言 むごん silent
🙄 あきれた roll eyes
😏 どや顔 どやがお smirk
😎 サングラス さんぐらす かっこいい cool sunglasses
🤓 メガネ めがね nerd
🥳 お祝い おいわい おめでとう party celebrate
🤩 憧れ あこがれ きらきら star struck
🥺 お願い おねがい ぴえん pleading
🥹 感動 かんどう 涙 なみだ tears
😢 泣く なく かなしい 悲しい cry sad
😭 大泣き おおなき 涙 なみだ かなしい cry sob
😔 落ち込む おちこむ sad
😞 残念 ざんねん disappointed
😕 困った こまった confused
😱 叫び さけび こわい scream
😨 怖い こわい fear
😳 赤面 せきめん てれ flushed
😲 驚き おどろき びっくり wow surprised
😮 びっくり おどろき wow surprise
🤯 頭が爆発 ばくはつ mind blown
😤 鼻息 はないき triumph
😠 怒る おこる いかり angry
😡 激怒 げきど いかり rage angry
😰 焦り あせり anxious
😩 疲れた つかれた tired
😴 眠い ねむい sleep
🤤 よだれ drool
🤒 発熱 ねつ fever
🤧 くしゃみ sneeze
🤖 ロボット ろぼっと robot ai
👻 おばけ ghost
💀 どくろ skull
💩 うんち poop
😸 笑う猫 ねこ えがお cat smile`,
  '手・人': `👍 いいね 親指 おやゆび ぐっど 了解 りょうかい good like thumbs up +1
👎 よくない だめ ぶー dislike bad thumbs down -1
👏 拍手 はくしゅ ぱちぱち clap applause
🙌 万歳 ばんざい やった hooray raised hands
🙏 お願い おねがい ありがとう 感謝 かんしゃ pray thanks please
👋 手を振る て ばいばい wave hello
👌 オーケー おーけー 了解 りょうかい ok
✌️ ピース ぴーす peace victory
🤞 幸運 こううん fingers crossed
🤟 愛してる あい love
🤘 ロック ろっく rock
🤙 電話 でんわ call
✋ 挙手 きょしゅ はい stop hand
💪 筋肉 きんにく がんばれ muscle strong
🤝 握手 あくしゅ handshake deal
🫶 ハートの手 はーと すき heart hands love
👊 グータッチ ぐー punch fist
✊ こぶし fight fist
☝️ 人差し指 ゆび point
👆 上 うえ up
👇 下 した down
👉 右 みぎ right
👈 左 ひだり left
👀 目 め 見た みた 確認 かくにん eyes look
🫣 ちら見 ちらみ peek
🙇 お辞儀 おじぎ ごめん ありがとう bow sorry
🙆 丸 まる おーけー ok
🙅 バツ ばつ だめ no
🤷 お手上げ わからない shrug
🤦 顔を覆う あちゃー facepalm
👩‍💻 プログラマー ぷろぐらまー coder developer
🧑‍🚀 宇宙飛行士 うちゅう astronaut`,
  'ハート・記号': `❤️ 赤いハート あか はーと 愛 あい 好き すき heart love
🧡 オレンジのハート おれんじ はーと orange heart
💛 黄色いハート きいろ はーと yellow heart
💚 緑のハート みどり はーと green heart
💙 青いハート あお はーと blue heart
💜 紫のハート むらさき はーと purple heart
🩷 ピンクのハート ぴんく はーと pink heart
🩵 水色のハート みずいろ はーと light blue heart
🤍 白いハート しろ はーと white heart
🖤 黒いハート くろ はーと black heart
💖 きらめくハート きらきら はーと sparkling heart
💕 二つのハート はーと love hearts
💔 失恋 しつれん はーと broken heart
❤️‍🔥 燃えるハート ほのお はーと fire heart
💯 満点 まんてん ひゃく 100 hundred perfect
✅ チェック ちぇっく 完了 かんりょう 確認 かくにん check done
☑️ チェック済み ちぇっく check
⭕ 丸 まる circle
❌ バツ ばつ cross
❓ はてな 質問 しつもん question
❗ びっくり 注意 ちゅうい exclamation
‼️ 二重感嘆符 びっくり double exclamation
⚠️ 注意 ちゅうい warning
🆗 オーケー おーけー ok
💬 吹き出し ふきだし chat
💭 考え中 かんがえ thought
💤 眠り ねむり sleep
💦 汗 あせ sweat
💥 爆発 ばくはつ boom
🎵 音符 おんぷ music
🔴 赤丸 あか red
🟢 緑丸 みどり green`,
  '動物・自然': `🐶 犬 いぬ dog
🐱 猫 ねこ にゃん cat
🐰 うさぎ rabbit
🦊 きつね fox
🐻 くま bear
🐼 パンダ ぱんだ panda
🐹 ハムスター はむすたー hamster
🐸 かえる frog
🐧 ペンギン ぺんぎん penguin
🐣 ひよこ chick
🐦 鳥 とり bird
🦉 ふくろう owl
🐴 馬 うま horse
🦄 ユニコーン ゆにこーん unicorn
🐝 蜂 はち bee
🐢 亀 かめ turtle
🐟 魚 さかな fish
🐙 たこ octopus
🐾 足跡 あしあと paw
🌸 桜 さくら 花 はな cherry blossom
🌹 バラ ばら 花 はな rose
🌻 ひまわり 花 はな sunflower
🌱 芽 め 成長 せいちょう seedling
🍀 四つ葉 よつば くろーばー clover luck
☀️ 太陽 たいよう はれ sun
🌙 月 つき moon
⭐ 星 ほし star
✨ キラキラ きらきら 輝き sparkles
🌈 虹 にじ rainbow
⚡ 雷 かみなり lightning
🔥 炎 ほのお 火 ひ あつい fire hot
❄️ 雪 ゆき snow`,
  '食べ物・飲み物': `🍎 りんご apple
🍓 いちご strawberry
🍌 バナナ ばなな banana
🍉 すいか watermelon
🍣 寿司 すし sushi
🍙 おにぎり rice
🍜 ラーメン らーめん ramen
🍛 カレー かれー curry
🍕 ピザ ぴざ pizza
🍔 ハンバーガー はんばーがー burger
🍟 ポテト ぽてと fries
🍞 パン ぱん bread
🍰 ケーキ けーき cake
🎂 誕生日 たんじょうび おめでとう birthday cake
🍩 ドーナツ どーなつ donut
🍪 クッキー くっきー cookie
🍫 チョコ ちょこ chocolate
🍦 アイス あいす ice cream
☕ コーヒー こーひー お疲れ おつかれ coffee
🍵 お茶 おちゃ お疲れ おつかれ tea
🍺 ビール びーる beer
🍻 乾杯 かんぱい cheers beer
🥂 乾杯 かんぱい toast
🍷 ワイン わいん wine`,
  'お祝い・活動・もの': `🎉 お祝い おいわい おめでとう くらっかー party popper celebrate tada
🎊 くす玉 くすだま おめでとう confetti
🎁 プレゼント ぷれぜんと gift
🎈 風船 ふうせん balloon
🏆 優勝 ゆうしょう trophy win
🥇 金メダル きんめだる gold medal
🎯 的中 てきちゅう target
🎮 ゲーム げーむ game
🎨 絵 え ぱれっと art
🎤 マイク まいく mic
⚽ サッカー さっかー soccer
⚾ 野球 やきゅう baseball
🚀 ロケット ろけっと rocket launch
✈️ 飛行機 ひこうき plane
🚗 車 くるま car
🚃 電車 でんしゃ train
🏠 家 いえ home
💡 ひらめき あいであ 電球 でんきゅう idea light bulb
📌 ピン ぴん pin
📝 メモ めも note
📚 本 ほん books
📷 カメラ かめら camera
💻 パソコン ぱそこん computer
📱 スマホ すまほ phone
🔧 工具 こうぐ wrench
🔍 検索 けんさく search
🔔 ベル べる bell
⏰ 時計 とけい clock
⏳ 砂時計 すなどけい wait
🏁 ゴール ごーる finish flag
🇯🇵 日本 にほん にっぽん 国旗 こっき japan flag
🏳️‍🌈 虹の旗 にじ はた rainbow flag`,
};

export const emojis = Object.entries(categories).map(([label, data]) => ({
  label, items: data.split('\n').map(line => {
    const [emoji, ...tags] = line.split(' ');
    return { emoji: emoji!, name: tags[0]!, tags: line };
  }),
}));
