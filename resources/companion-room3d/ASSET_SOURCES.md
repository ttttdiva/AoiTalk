# 鳴花ヒメの 3D の部屋: 素材の出どころ

外から取った素材は無い。形、模様、絵、光はすべて自作で、`117_Opus5.6_3DStudio/rooms/hime` の Python が作る。

| 物 | 作り方 |
| --- | --- |
| 建物、庭、家具、小物の形 | `rooms/hime/parts/*.py`(Blender の Python だけで組む) |
| 木目、畳、布などの模様 33 種 | `rooms/hime/textures/make_tiles.py` |
| 敷物、掛け軸、額、楽譜、画面などの絵 | `rooms/hime/textures/make_atlas.py`(実在の作品、商品、ロゴは描いていない) |
| 昼・夕方・夜の光 | `rooms/hime/bake.py`(Cycles で焼き込み) |

- `room.js` 部屋の描画、`live.js` カメラ・歩く・座る・光の色合い。
- 作り直し: 117 で `show.ps1 -Spp 512`、またはここで `node scripts/build_companion_front3d113.mjs --room <113> <117>`。部屋のデータは `apps/web/public/front3d113/engine.js` に入る(新しいファイル名を増やすとサーバーと Android の一覧も要るため)。
