#!/usr/bin/env bash
# 对已启动的服务做端到端冒烟（默认 http://127.0.0.1:8000）。
# 用法：BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
set -euo pipefail
BASE="${BASE_URL:-http://127.0.0.1:8000}"
PY="${PYTHON:-python3}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "== 1. 健康检查 =="
curl -fsS --retry-connrefused --retry 20 --retry-delay 1 "$BASE/healthz" \
  | "$PY" -c "import sys,json; d=json.load(sys.stdin); assert d['ok'] is True; print('healthz:', d)"

echo "== 2. 首页渲染 =="
curl -fsS "$BASE/" -o "$TMP/index.html"
grep -q "滩涂观测队 · 单队放行页" "$TMP/index.html"
grep -q 'name="w1s"' "$TMP/index.html"
echo "index ok ($(wc -c < "$TMP/index.html") bytes)"

echo "== 3. 演示情景 B（潮窗吃紧 -> 高地折返）HTML 流程 =="
LOC="$(curl -fsS -o /dev/null -w '%{redirect_url}' -X POST "$BASE/trips/demo" --data 'scenario=tight')"
TID="${LOC##*/}"
echo "created demo trip id=$TID -> $LOC"
curl -fsS "$BASE/trips/$TID" -o "$TMP/tight.html"
for text in "建议在高地折返" "05:56" "06:21" "07:35" "高地折返方案"; do
  grep -q "$text" "$TMP/tight.html" || { echo "页面缺少: $text"; exit 1; }
done
echo "tight page contains verdict + turnback times"

echo "== 4. JSON 时刻表判定 =="
curl -fsS "$BASE/api/trips/$TID/schedule" -o "$TMP/tight.json"
"$PY" - "$TMP/tight.json" <<'PYCODE'
import json, sys
v = json.load(open(sys.argv[1]))
assert v["verdict"] == "turnback", v["verdict"]
assert v["blocked"]["key"] == "l2back"
tb = v["turnback"]
assert tb["feasible"] and tb["dep_minute"] == 356 and tb["arr_minute"] == 381
print("tight schedule ok: verdict=turnback, blocked=l2back, turnback", tb["dep_minute"], "->", tb["arr_minute"])
PYCODE

echo "== 5. 潮窗更正（W2 结束 420 -> 470）后重算 =="
curl -fsS -X POST "$BASE/api/trips/$TID/parameters" \
  -H 'Content-Type: application/json' \
  -d '{"w1s":300,"w1e":480,"g1":25,"r1":25,"w2s":360,"w2e":470,"g2":20,"r2":25,"stay":45}' \
  -o "$TMP/corrected.json"
"$PY" - "$TMP/corrected.json" "$TID" <<'PYCODE'
import json, sys
d = json.load(open(sys.argv[1]))
s = d["schedule"]
assert s["verdict"] == "feasible", s["verdict"]
assert s["blocked"] is None
assert s["by_key"]["l1out"]["actual_arr"] == 356  # 已报到记录保留
assert d["trip"]["params_rev"] == 2
msgs = [e["message"] for e in d["events"] if e["kind"] == "params_corrected"]
assert msgs and "作废" in msgs[0] and "保留" in msgs[0]
print("correction ok: verdict=feasible, l1 actual 356 retained, rev=2, event logged")
PYCODE

echo "== 6. 新建行程并走完整四次过段（JSON API） =="
curl -fsS -X POST "$BASE/api/trips" -H 'Content-Type: application/json' \
  -d '{"team_name":"冒烟队","w1s":360,"w1e":600,"g1":30,"r1":30,"w2s":360,"w2e":570,"g2":20,"r2":20,"stay":20}' \
  -o "$TMP/create.json"
TID2="$("$PY" -c "import json;print(json.load(open('$TMP/create.json'))['trip']['id'])")"
echo "created fresh trip id=$TID2"
post() { curl -fsS -X POST "$BASE/api/trips/$TID2/crossings/$1/$2" -H 'Content-Type: application/json' -d "{\"minute\":$3}" -o /dev/null -w '%{http_code}'; }
[ "$(post l1out depart 360)" = "200" ]; echo "  l1out depart 360 ok"
[ "$(post l1out arrive 390)" = "200" ]; echo "  l1out arrive 390 ok"
[ "$(post l2out depart 390)" = "200" ]; echo "  l2out depart 390 ok"
[ "$(post l2out arrive 410)" = "200" ]; echo "  l2out arrive 410 ok"
[ "$(post l2back depart 430)" = "200" ]; echo "  l2back depart 430 ok"
[ "$(post l2back arrive 450)" = "200" ]; echo "  l2back arrive 450 ok"
[ "$(post l1back depart 450)" = "200" ]; echo "  l1back depart 450 ok"
[ "$(post l1back arrive 480)" = "200" ]; echo "  l1back arrive 480 ok"

curl -fsS "$BASE/api/trips/$TID2/schedule" -o "$TMP/final.json"
"$PY" - "$TMP/final.json" <<'PYCODE'
import json, sys
s = json.load(open(sys.argv[1]))
assert s["complete"] is True and s["verdict"] == "complete", s["verdict"]
assert s["return_shore"] == {"minute": 480, "kind": "actual", "key": "l1back"}
print("full flow ok: complete, actual return 08:00 (480)")
PYCODE

echo "== 7. 到达幂等：重复报到不覆盖第一笔 =="
curl -fsS -X POST "$BASE/api/trips/$TID2/crossings/l1out/arrive" \
  -H 'Content-Type: application/json' -d '{"minute":999}' -o "$TMP/dup.json"
"$PY" - "$TMP/dup.json" <<'PYCODE'
import json, sys
d = json.load(open(sys.argv[1]))
assert d["newly_recorded"] is False
assert d["view"]["schedule"]["by_key"]["l1out"]["actual_arr"] == 390
print("idempotent arrival ok: second arrival ignored, first=390 retained")
PYCODE

echo "== 8. 越窗出发被拒（新行程的未出发段） =="
curl -fsS -X POST "$BASE/api/trips" -H 'Content-Type: application/json' \
  -d '{"team_name":"闸门队","w1s":360,"w1e":600,"g1":30,"r1":30,"w2s":360,"w2e":570,"g2":20,"r2":20,"stay":20}' \
  -o "$TMP/gate-create.json"
TID3="$("$PY" -c "import json;print(json.load(open('$TMP/gate-create.json'))['trip']['id'])")"
CODE="$(curl -s -o "$TMP/gate.json" -w '%{http_code}' -X POST "$BASE/api/trips/$TID3/crossings/l1out/depart" -H 'Content-Type: application/json' -d '{"minute":590}')"
[ "$CODE" = "400" ]
"$PY" - "$TMP/gate.json" <<'PYCODE'
import json, sys
d = json.load(open(sys.argv[1]))
assert "无法在潮窗" in d["error"] or "不在潮窗" in d["error"]
print("gate rejected out-of-window departure:", d["error"][:80], "...")
PYCODE

echo
echo "ALL SMOKE CHECKS PASSED"
