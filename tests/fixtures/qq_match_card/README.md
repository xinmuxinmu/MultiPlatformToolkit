# QQ Music match-card public numerical fixtures

Fetched by HTTP on 2026-11-29 from the production entry
`https://game.y.qq.com/tmegames/qm_match_card/index.html`. These are public map
geometry and a public numerical module. No account responses or credentials are
included. The rules tests do not make network requests.

- `level_1.json`: `assets/resources/import/28/28ef27df-90c9-4dfa-b901-a53570128eb4.f4d81.json`,
  SHA256 `71417f17c080dae5edbf4ac3f25b38657165d9e589c3c1bd57d3209eb5448534`, 12 cards / 2 layers.
- `level_2.json`: `assets/resources/import/78/783ca031-46ad-4ccc-baf3-1fd618b5d9bf.22d2e.json`,
  SHA256 `8131b677b409e5b8d6a3f5f4348510cc7acc1b42a8b7b65c5947d38b38e4b218`, 315 cards / 19 layers.
- `official_map_adapter.js`: exact `OfficialMapAdapter` module slice from
  `assets/main/index.62521.js`, whose production bundle SHA256 is
  `c1840f817be43bf6dce58e512b175d0646b6b8f804e68e0e59a76435bc78d6b8`.
  The isolated UTF-8 slice SHA256 is
  `262b2db17468a4aa1d38408f02cb3872fc3ec00ef764d3a090df66ee22d48eb5`.
  Its original Cocos module wrapper is retained. Tests run only this pure module
  in a Node VM with synthetic card identities and a supplied random stream.

Public production engine `cocos2d-js-min.15c89.js` has SHA256
`76b1d1d705f23043f9b0ffcaafa9bd2ea220be9c159ed23aca4f932f31bf0978`.
Its `Rect.intersects` at character 675763 treats touching edges as intersecting;
`Node.getBoundingBoxToWorld` at character 138356 uses transformed content bounds
and active children. The card prefab has no child nodes. CardItem synchronously
sets lyrics card size to 69 x 114, star card size to 77 x 108; board scale is 1.8
for level 1 and 1 for level 2, with map coordinates multiplied by 10.

Timing was checked in the same production bundle's CardBoardRenderer, CardItem,
GamePage, update_popup and popup_manager modules. Modern board entry takes at
least 2/3 seconds for level 1 and 0.25 seconds for level 2, with the level timer
already running. A click takes 11/24 seconds through shrink, restore and flight;
the following 0.4-second match fade runs in parallel after logical elimination.
The final elimination records completion immediately and does not await fade.

The public resource
`assets/resources/import/0c/0ceced919.92914.json` is 8,488 bytes, SHA256
`bdbd09dad4a175e75fc4e5f1fefa97a2cab30ea6749c8af88b8691ac60d39bb8`.
Its `popup_update_enter` clip is 34/24 seconds. Level 2 starts only after both
that clip and image preload finish, followed by the popup's 0.12-second dismiss.
The level clock pauses for the actual transition, including any extra load or
computation time; the overall session remains playing and heartbeats continue.
These constants describe production animation minima, not invented timestamps.
