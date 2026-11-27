# Archived raw acceptance traces

Seventeen large raw JSONL traces were moved from this working tree on 2026-11-25; reports, scripts, small receipts and the architecture history remain in place. This is storage housekeeping, not a new acceptance result.

Local archive: `F:\Python\BonkScanner\.local\validator-stabilization-20261117-raw-archive-20261125\raw-jsonl.zip`
Archive SHA-256: `521f802fae9d66a9a23ed9cfb8c8059aba07d9cc1fc850b6383844e30243a395`
Manifest with original root, exact sizes and SHA-256: `F:\Python\BonkScanner\.local\validator-stabilization-20261117-raw-archive-20261125\manifest.json`
Restore all missing originals without overwriting changed files: `python "F:\Python\BonkScanner\.local\validator-stabilization-20261117-raw-archive-20261125\restore.py"`. The utility checks archive and per-entry hashes before writing and verifies each restored file. Historical references to these traces resolve after restoration. Archive content was independently extracted and compared by SHA-256 before the originals were removed.

Paths below are relative to this directory; SHA-256 identifies each original:

- `acceptance/live-game-20261117/scanner-24444.jsonl` — `4d4ee45fa3ba39ee442d5c8438b0be05a870c78286228de05be152f023884c7e` (243121 bytes)
- `acceptance/live-game-20261117/validator-21740-1255d56af2cb4bd696d9a6bc7d5a7254.jsonl` — `9fd37371727f9ae5f3f3bfbdbf7e4ff11c0184b6cf2268eee15ad405b46a4fa9` (4004765 bytes)
- `acceptance/live-game-20261117-fixed/scanner-25000.jsonl` — `0ea3bc58df319e0347c11d527a140a70fe6003d59c5ef3d640626c6a6ee6a7f7` (396617 bytes)
- `acceptance/live-game-20261117-fixed/validator-24212-b2a2cca01d944751b2df0325a85d5f61.jsonl` — `2ce7c1ebff8b106144cd91882a01c4e1a6427d0e31d0fdf626d85b0ae042ee21` (17581372 bytes)
- `acceptance/live-game-20261117-ipcfix/guarded_capture/samples.jsonl` — `6864033650e32be717eaf94440c13a21625a6b0f9aaadd1d754c87947048adc7` (334139 bytes)
- `acceptance/live-game-20261117-ipcfix/scanner-4900.jsonl` — `35174fc6bbb654d77dc077b2df80c934a1b8c2834f3d25a79bca895cbc251397` (713201 bytes)
- `acceptance/live-game-20261117-ipcfix/validator-31336-6626c831c1ef41e4946fd05a9d1feb2a.jsonl` — `41e08563f9707b30094c3a97b5241edcddfbe6357553d2ea8b5b4f418d31ba3c` (59807540 bytes)
- `acceptance/live-game-20261117-observertrace/resources_25m.jsonl` — `5d5cd674335fffcc2d0c352c5898cf0583f0b2a839139380d54404ae2f579873` (236170 bytes)
- `acceptance/live-game-20261117-observertrace/scanner-34136.jsonl` — `7fe9c15d646064774141c76b271be3eef8873ea5af153e399dda106c8c6e2251` (321085 bytes)
- `acceptance/live-game-20261117-observertrace/validator-27656-a86d9b57600c499586b44e2201b2cfeb.jsonl` — `856e6ab6d007b465821de046f257629bcbf815afafaf5a1d3a6f1f84a772aa08` (5529860 bytes)
- `acceptance/live-game-20261117-observertrace/validator-33548-1aded789828342e589fe766d4dab4754.jsonl` — `8ab5c4d3491052a1ccecc936e0364cbbfaa421e83e9bdbfe3c48cca24f464df5` (5139957 bytes)
- `acceptance/live-game-20261117-recoveryprobe/resources_25m.jsonl` — `0074460e84ce014e87337aaf17fbabe0ad3770eb5b83032a3b344b933ad10648` (166791 bytes)
- `acceptance/live-game-20261117-recoveryprobe/scanner-1124.jsonl` — `154d43b571c65ecbcc56b23bca6c4a6f8214702269c3082e1ef69df3716b778c` (354713 bytes)
- `acceptance/live-game-20261117-recoveryprobe/validator-33752-e80b08ac671a40f7a35f398e51ab37a9.jsonl` — `ea14bf91369500b117f77dba1b65ed447ffd5cdec5a380da3b2dd913d4e490d2` (9815022 bytes)
- `acceptance/live-game-20261117-workertrace/resources_25m.jsonl` — `d9643b678245b1f9badad9d262ab1aca577a9f301e41523611d23819568c33ec` (256390 bytes)
- `acceptance/live-game-20261117-workertrace/scanner-31876.jsonl` — `86918d2dc5aae98de822f6bc1c5ca7460c7dcc5f1a871a1ee70573414ae71897` (583746 bytes)
- `acceptance/live-game-20261117-workertrace/validator-26332-d0cdb650fbb043e3843a86d7f9da3ccf.jsonl` — `c8fbedbc66f89cd940064a9b83ac70b048987f3acd55d0fc1f826021a6363769` (2883518 bytes)
