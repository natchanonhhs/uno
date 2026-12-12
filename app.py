import random
import string
import threading
import time
import uuid
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

COLORS = ["red", "yellow", "green", "blue"]
COLOR_NAMES_TH = {
    "red": "สีแดง",
    "yellow": "สีเหลือง",
    "green": "สีเขียว",
    "blue": "สีน้ำเงิน",
    "wild": "ไพ่พิเศษ",
}

ROOMS = {}
ROOMS_LOCK = threading.Lock()


def generate_room_code():
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        code = "".join(random.choice(chars) for _ in range(6))
        if code not in ROOMS:
            return code


def create_official_deck():
    """สร้างสำรับไพ่ UNO มาตรฐาน 108 ใบตามกติกาสากล"""
    deck = []
    card_id = 1
    for color in COLORS:
        deck.append({"id": card_id, "color": color, "value": "0"})
        card_id += 1
        for val in ["1", "2", "3", "4", "5", "6", "7", "8", "9", "skip", "reverse", "draw2"]:
            for _ in range(2):
                deck.append({"id": card_id, "color": color, "value": val})
                card_id += 1
    for val in ["wild", "wild4"]:
        for _ in range(4):
            deck.append({"id": card_id, "color": "wild", "value": val})
            card_id += 1
    random.shuffle(deck)
    return deck


def card_points(card):
    val = card["value"]
    if val.isdigit():
        return int(val)
    if val in ("skip", "reverse", "draw2"):
        return 20
    return 50


def card_label(card):
    names = {
        "skip": "Skip",
        "reverse": "Reverse",
        "draw2": "+2",
        "wild": "Wild",
        "wild4": "Wild +4",
    }
    v = names.get(card["value"], card["value"])
    if card["color"] == "wild":
        return v
    return f"{COLOR_NAMES_TH[card['color']]} {v}"


def can_play_card(card, top_card, current_color):
    if card["color"] == "wild":
        return True
    return card["color"] == current_color or card["value"] == top_card["value"]


def add_log(room, text):
    room["logs"].append(text)
    if len(room["logs"]) > 40:
        room["logs"] = room["logs"][-40:]


def next_turn_index(room, steps=1):
    n = len(room["order"])
    return (room["turn_index"] + room["direction"] * steps) % n


def draw_cards(room, player_id, count):
    drawn = []
    for _ in range(count):
        if not room["draw_pile"]:
            if len(room["discard_pile"]) > 1:
                top = room["discard_pile"][-1]
                rest = room["discard_pile"][:-1]
                random.shuffle(rest)
                room["draw_pile"] = rest
                room["discard_pile"] = [top]
                add_log(room, "ไพ่กองจั่วหมด ระบบสับไพ่จากกองทิ้งกลับมาใช้งานใหม่")
            else:
                break
        card = room["draw_pile"].pop()
        room["hands"][player_id].append(card)
        drawn.append(card)
    if drawn:
        room["uno_called"][player_id] = False
    return drawn


def init_round(room):
    deck = create_official_deck()
    order = room["order"]
    room["hands"] = {pid: [] for pid in order}
    room["uno_called"] = {pid: False for pid in order}
    room["pre_uno"] = {pid: False for pid in order}
    room["draw_pile"] = deck
    room["discard_pile"] = []
    room["direction"] = 1
    room["turn_index"] = 0
    room["drawn_card_id"] = None
    room["pending_challenge"] = None
    room["pending_first_wild"] = False
    room["round_winner"] = None
    room["match_winner"] = None
    room["logs"] = []

    for _ in range(7):
        for pid in order:
            draw_cards(room, pid, 1)

    while True:
        first_card = room["draw_pile"].pop()
        if first_card["value"] == "wild4":
            room["draw_pile"].insert(0, first_card)
            random.shuffle(room["draw_pile"])
        else:
            break

    room["discard_pile"].append(first_card)
    room["current_color"] = first_card["color"] if first_card["color"] != "wild" else "red"
    add_log(room, f"เริ่มรอบที่ {room['round_num']} ไพ่เริ่มต้นคือ {card_label(first_card)}")

    first_pid = order[0]
    first_name = room["players"][first_pid]["name"]
    val = first_card["value"]

    if val == "wild":
        room["pending_first_wild"] = True
        add_log(room, f"ไพ่ใบแรกเป็น Wild — {first_name} ได้สิทธิ์เลือกสีเริ่มต้น")
    elif val == "skip":
        add_log(room, f"ไพ่ใบแรกเป็น Skip — ข้ามตาของ {first_name}")
        room["turn_index"] = next_turn_index(room, 1)
    elif val == "reverse":
        room["direction"] = -1
        if len(order) == 2:
            room["turn_index"] = 1
            second_name = room["players"][order[1]]["name"]
            add_log(room, f"ไพ่ใบแรกเป็น Reverse (2 ผู้เล่น) — ข้ามตาไปที่ {second_name}")
        else:
            room["turn_index"] = len(order) - 1
            starter = room["players"][order[room["turn_index"]]]["name"]
            add_log(room, f"ไพ่ใบแรกเป็น Reverse — เล่นทวนเข็มนาฬิกา เริ่มที่ {starter}")
    elif val == "draw2":
        draw_cards(room, first_pid, 2)
        add_log(room, f"ไพ่ใบแรกเป็น +2 — {first_name} จั่ว 2 ใบและถูกข้ามตา")
        room["turn_index"] = next_turn_index(room, 1)

    room["bot_ready_at"] = time.time() + 1.2


def finish_round(room, winner_id):
    winner = room["players"][winner_id]
    round_score = 0
    for pid in room["order"]:
        if pid != winner_id:
            round_score += sum(card_points(c) for c in room["hands"][pid])
    winner["score"] += round_score
    room["round_winner"] = {
        "id": winner_id,
        "name": winner["name"],
        "round_score": round_score,
        "total_score": winner["score"],
    }
    add_log(room, f"{winner['name']} ชนะรอบนี้ ได้รับ +{round_score} คะแนน (รวม {winner['score']} คะแนน)")
    if winner["score"] >= room["target_score"]:
        room["match_winner"] = winner["name"]
        add_log(room, f"{winner['name']} ทำคะแนนครบ {room['target_score']} คะแนน คว้าแชมป์การแข่งขัน")


def resolve_challenge(room, do_challenge):
    pc = room["pending_challenge"]
    if not pc:
        return
    room["pending_challenge"] = None
    suspect_id = pc["suspect_id"]
    target_id = pc["target_id"]
    suspect_name = room["players"][suspect_id]["name"]
    target_name = room["players"][target_id]["name"]

    if not do_challenge:
        draw_cards(room, target_id, 4)
        add_log(room, f"{target_name} ยอมรับ Wild +4 จั่ว 4 ใบและถูกข้ามตา")
        room["turn_index"] = next_turn_index(room, 2)
        return

    if pc["was_illegal"]:
        draw_cards(room, suspect_id, 4)
        add_log(room, f"ท้าตรวจสอบสำเร็จ! {suspect_name} มีไพ่สีตรงกับกองกลางอยู่แล้ว จึงต้องจั่ว 4 ใบแทน")
        room["turn_index"] = room["order"].index(target_id)
    else:
        draw_cards(room, target_id, 6)
        add_log(room, f"ท้าตรวจสอบพลาด! {suspect_name} ลง +4 ถูกต้อง {target_name} ถูกปรับจั่ว 6 ใบและเสียตาเดิน")
        room["turn_index"] = next_turn_index(room, 2)


def execute_play_card(room, player_id, card_id, chosen_color=None):
    hand = room["hands"].get(player_id, [])
    card = next((c for c in hand if c["id"] == card_id), None)
    if not card:
        return False, "ไม่พบไพ่ใบนี้ในมือ"

    top_card = room["discard_pile"][-1]
    prev_color = room["current_color"]

    if not can_play_card(card, top_card, prev_color):
        return False, "ไพ่ไม่ตรงสีหรือสัญลักษณ์กับกองกลาง"
    if card["color"] == "wild" and chosen_color not in COLORS:
        return False, "กรุณาเลือกสีสำหรับไพ่ Wild"

    had_matching_color = any(c["id"] != card_id and c["color"] == prev_color for c in hand)
    hand.remove(card)
    room["discard_pile"].append(card)
    room["drawn_card_id"] = None
    room["current_color"] = chosen_color if card["color"] == "wild" else card["color"]

    player = room["players"][player_id]
    color_note = f" (เปลี่ยนเป็น{COLOR_NAMES_TH[chosen_color]})" if card["color"] == "wild" else ""
    add_log(room, f"{player['name']} ลงไพ่ {card_label(card)}{color_note}")

    if len(hand) == 0:
        finish_round(room, player_id)
        return True, "OK"

    if len(hand) == 1:
        if player["is_bot"]:
            if random.random() < 0.78:
                room["uno_called"][player_id] = True
                add_log(room, f"{player['name']} ประกาศ UNO!")
        elif room["pre_uno"].get(player_id):
            room["uno_called"][player_id] = True
            room["pre_uno"][player_id] = False
            add_log(room, f"{player['name']} ประกาศ UNO!")
    else:
        room["uno_called"][player_id] = False
        room["pre_uno"][player_id] = False

    val = card["value"]
    n = len(room["order"])

    if val == "reverse":
        room["direction"] *= -1
        if n == 2:
            add_log(room, f"Reverse (2 ผู้เล่น) — {player['name']} ได้เล่นต่อทันที")
        else:
            dir_text = "ตามเข็มนาฬิกา" if room["direction"] == 1 else "ทวนเข็มนาฬิกา"
            add_log(room, f"เปลี่ยนทิศทางการเล่นเป็น{dir_text}")
            room["turn_index"] = next_turn_index(room, 1)
    elif val == "skip":
        skip_id = room["order"][next_turn_index(room, 1)]
        add_log(room, f"{room['players'][skip_id]['name']} ถูกข้ามตา")
        room["turn_index"] = next_turn_index(room, 2)
    elif val == "draw2":
        target_id = room["order"][next_turn_index(room, 1)]
        draw_cards(room, target_id, 2)
        add_log(room, f"{room['players'][target_id]['name']} จั่วไพ่ 2 ใบและถูกข้ามตา")
        room["turn_index"] = next_turn_index(room, 2)
    elif val == "wild4":
        target_id = room["order"][next_turn_index(room, 1)]
        room["pending_challenge"] = {
            "suspect_id": player_id,
            "suspect_name": player["name"],
            "target_id": target_id,
            "was_illegal": had_matching_color,
            "prev_color": prev_color,
        }
        if room["players"][target_id]["is_bot"]:
            resolve_challenge(room, random.random() < 0.35)
        else:
            target_name = room["players"][target_id]["name"]
            add_log(room, f"{player['name']} ลง Wild +4 — รอ {target_name} ตัดสินใจท้าตรวจสอบหรือยอมรับ")
    else:
        room["turn_index"] = next_turn_index(room, 1)

    room["bot_ready_at"] = time.time() + 1.2
    return True, "OK"


def maybe_run_bot_turn(room):
    if room["status"] != "playing" or room["round_winner"]:
        return
    if room["pending_challenge"] or room["pending_first_wild"]:
        return
    if time.time() < room.get("bot_ready_at", 0):
        return

    active_pid = room["order"][room["turn_index"]]
    active_player = room["players"].get(active_pid)
    if not active_player or not active_player["is_bot"]:
        return

    hand = room["hands"][active_pid]
    top_card = room["discard_pile"][-1]
    curr_color = room["current_color"]

    if room["drawn_card_id"] is not None:
        drawn_card = next((c for c in hand if c["id"] == room["drawn_card_id"]), None)
        if drawn_card and can_play_card(drawn_card, top_card, curr_color):
            best_color = None
            if drawn_card["color"] == "wild":
                counts = {col: sum(1 for c in hand if c["color"] == col) for col in COLORS}
                best_color = max(counts, key=counts.get)
            execute_play_card(room, active_pid, drawn_card["id"], best_color)
        else:
            room["drawn_card_id"] = None
            room["turn_index"] = next_turn_index(room, 1)
            add_log(room, f"{active_player['name']} เก็บไพ่ไว้และผ่านตา")
            room["bot_ready_at"] = time.time() + 1.2
        return

    playable = [c for c in hand if can_play_card(c, top_card, curr_color)]
    if playable:
        non_wd4 = [c for c in playable if c["value"] != "wild4"]
        pool = non_wd4 if non_wd4 else playable
        pool.sort(key=lambda c: 0 if c["value"] in ("draw2", "skip", "reverse") else (1 if c["color"] != "wild" else 2))
        chosen = pool[0]
        best_color = None
        if chosen["color"] == "wild":
            counts = {col: sum(1 for c in hand if c["color"] == col) for col in COLORS}
            best_color = max(counts, key=counts.get)
        execute_play_card(room, active_pid, chosen["id"], best_color)
    else:
        drawn = draw_cards(room, active_pid, 1)
        if drawn and can_play_card(drawn[0], top_card, curr_color):
            card = drawn[0]
            best_color = None
            if card["color"] == "wild":
                counts = {col: sum(1 for c in hand if c["color"] == col) for col in COLORS}
                best_color = max(counts, key=counts.get)
            add_log(room, f"{active_player['name']} จั่วไพ่และลงได้ทันที")
            execute_play_card(room, active_pid, card["id"], best_color)
        else:
            add_log(room, f"{active_player['name']} จั่วไพ่ 1 ใบและผ่านตา")
            room["turn_index"] = next_turn_index(room, 1)
            room["bot_ready_at"] = time.time() + 1.2


def serialize_room_for_player(room, player_id):
    players_list = [room["players"][pid] for pid in room["order"]]
    base = {
        "code": room["code"],
        "host_id": room["host_id"],
        "status": room["status"],
        "target_score": room["target_score"],
        "players": players_list,
    }
    if room["status"] != "playing":
        return base

    active_pid = room["order"][room["turn_index"]]
    top_card = room["discard_pile"][-1]
    my_hand = room["hands"].get(player_id, [])

    playable_ids = []
    if (
        active_pid == player_id
        and not room["round_winner"]
        and not room["pending_challenge"]
        and not room["pending_first_wild"]
    ):
        for c in my_hand:
            if room["drawn_card_id"] is not None:
                if c["id"] == room["drawn_card_id"] and can_play_card(c, top_card, room["current_color"]):
                    playable_ids.append(c["id"])
            elif can_play_card(c, top_card, room["current_color"]):
                playable_ids.append(c["id"])

    opponents = []
    for pid in room["order"]:
        if pid != player_id:
            p = room["players"][pid]
            h_len = len(room["hands"].get(pid, []))
            called = room["uno_called"].get(pid, False)
            opponents.append(
                {
                    "id": pid,
                    "name": p["name"],
                    "is_bot": p["is_bot"],
                    "score": p["score"],
                    "card_count": h_len,
                    "uno_called": called,
                    "can_catch_uno": h_len == 1 and not called and not room["round_winner"],
                    "is_turn": active_pid == pid and not room["round_winner"],
                }
            )

    base.update(
        {
            "round_num": room["round_num"],
            "direction": room["direction"],
            "active_pid": active_pid,
            "active_name": room["players"][active_pid]["name"],
            "current_color": room["current_color"],
            "top_card": top_card,
            "draw_pile_count": len(room["draw_pile"]),
            "me": {
                "id": player_id,
                "name": room["players"][player_id]["name"] if player_id in room["players"] else "ผู้ชม",
                "hand": my_hand,
                "playable_ids": playable_ids,
                "uno_called": room["uno_called"].get(player_id, False),
                "pre_uno": room["pre_uno"].get(player_id, False),
                "drawn_card_id": room["drawn_card_id"],
                "is_turn": active_pid == player_id and not room["round_winner"],
            },
            "opponents": opponents,
            "pending_challenge": room["pending_challenge"],
            "pending_first_wild": room["pending_first_wild"],
            "round_winner": room["round_winner"],
            "match_winner": room["match_winner"],
            "logs": room["logs"],
        }
    )
    return base


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/api/create_room", methods=["POST"])
def api_create_room():
    data = request.json or {}
    player_id = data.get("player_id") or str(uuid.uuid4())
    name = (data.get("name") or "หัวหน้าห้อง").strip()[:18]
    target_score = int(data.get("target_score", 500))

    with ROOMS_LOCK:
        code = generate_room_code()
        ROOMS[code] = {
            "code": code,
            "host_id": player_id,
            "status": "lobby",
            "target_score": target_score,
            "round_num": 1,
            "order": [player_id],
            "players": {
                player_id: {"id": player_id, "name": name, "is_bot": False, "score": 0}
            },
        }
        return jsonify(serialize_room_for_player(ROOMS[code], player_id))


@app.route("/api/join_room", methods=["POST"])
def api_join_room():
    data = request.json or {}
    player_id = data.get("player_id")
    name = (data.get("name") or "ผู้เล่น").strip()[:18]
    code = (data.get("code") or "").strip().upper()

    with ROOMS_LOCK:
        room = ROOMS.get(code)
        if not room:
            return jsonify({"error": "ไม่พบรหัสห้องนี้ กรุณาตรวจสอบอีกครั้ง"}), 404
        if player_id not in room["players"]:
            if room["status"] != "lobby":
                return jsonify({"error": "ห้องนี้เริ่มการแข่งขันไปแล้ว"}), 400
            if len(room["order"]) >= 4:
                return jsonify({"error": "ห้องนี้มีผู้เล่นครบ 4 คนแล้ว"}), 400
            room["order"].append(player_id)
            room["players"][player_id] = {"id": player_id, "name": name, "is_bot": False, "score": 0}
        return jsonify(serialize_room_for_player(room, player_id))


@app.route("/api/add_bot", methods=["POST"])
def api_add_bot():
    data = request.json or {}
    code = (data.get("code") or "").upper()
    player_id = data.get("player_id")
    with ROOMS_LOCK:
        room = ROOMS.get(code)
        if not room or room["host_id"] != player_id or room["status"] != "lobby":
            return jsonify({"error": "ไม่สามารถเพิ่มบอทได้"}), 400
        if len(room["order"]) >= 4:
            return jsonify({"error": "ผู้เล่นครบ 4 คนแล้ว"}), 400
        bot_names = ["Bot Alpha", "Bot Bravo", "Bot Charlie"]
        bot_id = "bot_" + uuid.uuid4().hex[:6]
        bot_name = bot_names[(len(room["order"]) - 1) % len(bot_names)]
        room["order"].append(bot_id)
        room["players"][bot_id] = {"id": bot_id, "name": bot_name, "is_bot": True, "score": 0}
        return jsonify(serialize_room_for_player(room, player_id))


@app.route("/api/start_game", methods=["POST"])
def api_start_game():
    data = request.json or {}
    code = (data.get("code") or "").upper()
    player_id = data.get("player_id")
    with ROOMS_LOCK:
        room = ROOMS.get(code)
        if not room or room["host_id"] != player_id:
            return jsonify({"error": "เฉพาะหัวหน้าห้องเท่านั้นที่เริ่มเกมได้"}), 403
        if len(room["order"]) < 2:
            return jsonify({"error": "ต้องมีผู้เล่นอย่างน้อย 2 คนจึงจะเริ่มเกมได้"}), 400
        room["status"] = "playing"
        room["round_num"] = 1
        for p in room["players"].values():
            p["score"] = 0
        init_round(room)
        return jsonify(serialize_room_for_player(room, player_id))


@app.route("/api/state", methods=["GET"])
def api_state():
    code = (request.args.get("code") or "").upper()
    player_id = request.args.get("player_id") or ""
    with ROOMS_LOCK:
        room = ROOMS.get(code)
        if not room:
            return jsonify({"error": "ไม่พบข้อมูลห้อง"}), 404
        maybe_run_bot_turn(room)
        return jsonify(serialize_room_for_player(room, player_id))


@app.route("/api/action", methods=["POST"])
def api_action():
    data = request.json or {}
    code = (data.get("code") or "").upper()
    player_id = data.get("player_id")
    act = data.get("type")

    with ROOMS_LOCK:
        room = ROOMS.get(code)
        if not room or room["status"] != "playing":
            return jsonify({"error": "สถานะห้องไม่ถูกต้อง"}), 400

        active_pid = room["order"][room["turn_index"]]

        if act == "NEXT_ROUND":
            if room["host_id"] != player_id or not room["round_winner"] or room["match_winner"]:
                return jsonify({"error": "ไม่สามารถเริ่มรอบถัดไปได้"}), 400
            room["round_num"] += 1
            init_round(room)
            return jsonify(serialize_room_for_player(room, player_id))

        if room["round_winner"]:
            return jsonify(serialize_room_for_player(room, player_id))

        if act == "FIRST_WILD":
            color = data.get("color")
            if not room["pending_first_wild"] or player_id != active_pid or color not in COLORS:
                return jsonify({"error": "ไม่สามารถเลือกสีได้"}), 400
            room["current_color"] = color
            room["pending_first_wild"] = False
            add_log(room, f"{room['players'][player_id]['name']} เลือก {COLOR_NAMES_TH[color]} เป็นสีเริ่มต้น")
            room["bot_ready_at"] = time.time() + 1.2
            return jsonify(serialize_room_for_player(room, player_id))

        if act == "CALL_UNO":
            hand = room["hands"].get(player_id, [])
            if len(hand) == 1:
                if not room["uno_called"][player_id]:
                    room["uno_called"][player_id] = True
                    add_log(room, f"{room['players'][player_id]['name']} ประกาศ UNO!")
            elif len(hand) == 2 and player_id == active_pid:
                room["pre_uno"][player_id] = not room["pre_uno"].get(player_id, False)
            return jsonify(serialize_room_for_player(room, player_id))

        if act == "CATCH_UNO":
            target_id = data.get("target_id")
            target_hand = room["hands"].get(target_id, [])
            if target_id and target_id != player_id and len(target_hand) == 1 and not room["uno_called"].get(target_id):
                draw_cards(room, target_id, 2)
                catcher = room["players"][player_id]["name"]
                caught = room["players"][target_id]["name"]
                add_log(room, f"{catcher} จับผิด {caught} ที่ลืมประกาศ UNO! ปรับจั่ว 2 ใบ")
            return jsonify(serialize_room_for_player(room, player_id))

        if act == "CHALLENGE":
            pc = room["pending_challenge"]
            if not pc or pc["target_id"] != player_id:
                return jsonify({"error": "ไม่มีรายการให้ท้าตรวจสอบ"}), 400
            resolve_challenge(room, bool(data.get("do_challenge")))
            room["bot_ready_at"] = time.time() + 1.2
            return jsonify(serialize_room_for_player(room, player_id))

        if room["pending_challenge"] or room["pending_first_wild"] or player_id != active_pid:
            return jsonify({"error": "ยังไม่ถึงตาของคุณ"}), 400

        if act == "DRAW_CARD":
            if room["drawn_card_id"] is not None:
                return jsonify({"error": "คุณจั่วไพ่ในตานี้ไปแล้ว"}), 400
            drawn = draw_cards(room, player_id, 1)
            if not drawn:
                room["turn_index"] = next_turn_index(room, 1)
            else:
                card = drawn[0]
                top_card = room["discard_pile"][-1]
                add_log(room, f"{room['players'][player_id]['name']} จั่วไพ่ 1 ใบ")
                if can_play_card(card, top_card, room["current_color"]):
                    room["drawn_card_id"] = card["id"]
                else:
                    room["turn_index"] = next_turn_index(room, 1)
            room["bot_ready_at"] = time.time() + 1.2
            return jsonify(serialize_room_for_player(room, player_id))

        if act == "PASS_TURN":
            if room["drawn_card_id"] is None:
                return jsonify({"error": "ไม่สามารถผ่านตาได้"}), 400
            room["drawn_card_id"] = None
            room["turn_index"] = next_turn_index(room, 1)
            add_log(room, f"{room['players'][player_id]['name']} เก็บไพ่ไว้และผ่านตา")
            room["bot_ready_at"] = time.time() + 1.2
            return jsonify(serialize_room_for_player(room, player_id))

        if act == "PLAY_CARD":
            card_id = int(data.get("card_id"))
            chosen_color = data.get("chosen_color")
            if room["drawn_card_id"] is not None and card_id != room["drawn_card_id"]:
                return jsonify({"error": "หลังจั่วไพ่ สามารถลงได้เฉพาะไพ่ใบที่เพิ่งจั่วเท่านั้น"}), 400
            ok, msg = execute_play_card(room, player_id, card_id, chosen_color)
            if not ok:
                return jsonify({"error": msg}), 400
            return jsonify(serialize_room_for_player(room, player_id))

        return jsonify({"error": "คำสั่งไม่ถูกต้อง"}), 400


HTML_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>UNO Official Python Multiplayer</title>
  <style>
    :root {
      --red: #d92323;
      --yellow: #eab308;
      --green: #16a34a;
      --blue: #1d4ed8;
      --bg-main: #0b0f17;
      --bg-panel: #131926;
      --bg-elevated: #1b2336;
      --border: #2a354d;
      --text-main: #f1f5f9;
      --text-muted: #94a3b8;
      --accent: #eab308;
    }
    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    }
    body {
      background: var(--bg-main);
      color: var(--text-main);
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }
    header {
      background: var(--bg-panel);
      border-bottom: 1px solid var(--border);
      padding: 12px 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .brand-mark {
      background: var(--red);
      color: #fff;
      font-weight: 900;
      font-style: italic;
      font-size: 1.2rem;
      padding: 4px 12px;
      border-radius: 6px;
      border: 2px solid var(--yellow);
      letter-spacing: 1px;
    }
    .brand-title { font-size: 0.95rem; font-weight: 700; }
    .brand-sub { font-size: 0.78rem; color: var(--text-muted); }

    input, select, button {
      background: var(--bg-elevated);
      color: var(--text-main);
      border: 1px solid var(--border);
      padding: 10px 14px;
      border-radius: 8px;
      font-size: 0.92rem;
      outline: none;
    }
    input:focus, select:focus { border-color: var(--accent); }
    button { cursor: pointer; font-weight: 600; transition: 0.15s ease; }
    button:hover:not(:disabled) { filter: brightness(1.15); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-primary { background: var(--red); border-color: #f87171; color: #fff; }
    .btn-secondary { background: #1e293b; border-color: #475569; }

    .container {
      max-width: 1280px;
      width: 100%;
      margin: 0 auto;
      padding: 20px;
      flex: 1;
    }
    .lobby-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(310px, 1fr));
      gap: 20px;
      margin-top: 10px;
    }
    .card-box {
      background: var(--bg-panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 22px;
    }
    .card-box h2 { font-size: 1.15rem; margin-bottom: 6px; }
    .card-box p { font-size: 0.86rem; color: var(--text-muted); margin-bottom: 16px; line-height: 1.5; }
    .form-group { margin-bottom: 14px; }
    .form-group label { display: block; font-size: 0.82rem; color: var(--text-muted); margin-bottom: 6px; }
    .form-group input, .form-group select { width: 100%; }

    .room-header-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
      margin-bottom: 16px;
    }
    .room-code-display {
      font-size: 1.6rem;
      font-weight: 800;
      letter-spacing: 4px;
      color: var(--accent);
      background: var(--bg-elevated);
      padding: 6px 16px;
      border-radius: 8px;
      border: 1px dashed var(--accent);
    }
    .seat-list {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }
    .seat-item {
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .badge {
      font-size: 0.72rem;
      padding: 2px 8px;
      border-radius: 4px;
      font-weight: 700;
      background: #334155;
    }
    .badge-host { background: #854d0e; color: #fef08a; }

    .game-layout { display: grid; grid-template-columns: 1fr 290px; gap: 16px; }
    @media (max-width: 920px) { .game-layout { grid-template-columns: 1fr; } }

    .board-table {
      background: radial-gradient(circle at center, #163a30 0%, #0d231d 80%);
      border: 2px solid #26463d;
      border-radius: 18px;
      padding: 16px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      min-height: 550px;
      gap: 14px;
    }
    .opponents-strip { display: flex; justify-content: center; flex-wrap: wrap; gap: 10px; }
    .opp-card {
      background: rgba(15, 23, 36, 0.88);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 14px;
      min-width: 145px;
      text-align: center;
    }
    .opp-card.active { border-color: var(--accent); box-shadow: 0 0 14px rgba(234, 179, 8, 0.35); }
    .uno-status {
      display: inline-block;
      margin-top: 4px;
      background: var(--red);
      color: #fff;
      font-size: 0.72rem;
      font-weight: 800;
      padding: 2px 8px;
      border-radius: 4px;
    }
    .catch-btn {
      margin-top: 6px;
      background: var(--yellow);
      color: #000;
      font-size: 0.75rem;
      padding: 4px 10px;
      border: none;
    }

    .center-zone { display: flex; flex-direction: column; align-items: center; gap: 12px; }
    .meta-bar {
      background: rgba(11, 15, 23, 0.85);
      border: 1px solid var(--border);
      padding: 6px 16px;
      border-radius: 999px;
      font-size: 0.84rem;
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
      justify-content: center;
    }
    .color-indicator {
      width: 14px;
      height: 14px;
      border-radius: 50%;
      border: 2px solid #fff;
      display: inline-block;
      vertical-align: middle;
    }
    .piles { display: flex; align-items: center; gap: 24px; }

    .uno-card {
      width: 84px;
      height: 126px;
      background: #fff;
      border-radius: 10px;
      padding: 5px;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.45);
      user-select: none;
      transition: transform 0.15s ease;
      flex-shrink: 0;
    }
    .uno-card-inner {
      width: 100%;
      height: 100%;
      border-radius: 7px;
      position: relative;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
    }
    .bg-red { background: var(--red); }
    .bg-yellow { background: var(--yellow); }
    .bg-green { background: var(--green); }
    .bg-blue { background: var(--blue); }
    .bg-wild {
      background: conic-gradient(var(--red) 0deg 90deg, var(--blue) 90deg 180deg, var(--yellow) 180deg 270deg, var(--green) 270deg 360deg);
    }
    .oval {
      width: 78%;
      height: 82%;
      background: #fff;
      border-radius: 50%;
      transform: rotate(22deg);
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .val-center { transform: rotate(-22deg); font-size: 1.8rem; font-weight: 900; }
    .txt-red { color: var(--red); }
    .txt-yellow { color: #ca8a04; }
    .txt-green { color: var(--green); }
    .txt-blue { color: var(--blue); }
    .txt-wild { color: #0f172a; font-size: 1.25rem; }
    .corner {
      position: absolute;
      color: #fff;
      font-size: 0.82rem;
      font-weight: 800;
      text-shadow: 1px 1px 2px rgba(0,0,0,0.8);
    }
    .c-tl { top: 4px; left: 6px; }
    .c-br { bottom: 4px; right: 6px; transform: rotate(180deg); }

    .deck-box { text-align: center; cursor: pointer; }
    .deck-box .uno-card-inner { background: #111827; }
    .deck-box .oval { background: var(--red); border: 2px solid var(--yellow); }
    .deck-box .val-center { color: var(--yellow); font-size: 1.15rem; font-style: italic; }
    .deck-label { font-size: 0.76rem; color: #cbd5e1; margin-top: 6px; }

    .hand-panel {
      background: rgba(11, 15, 23, 0.88);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 12px 14px;
    }
    .hand-panel.active { border-color: var(--accent); box-shadow: 0 0 18px rgba(234, 179, 8, 0.25); }
    .hand-toolbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 10px;
    }
    .hand-cards { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; min-height: 132px; }
    .hand-cards .uno-card.playable {
      cursor: pointer;
      box-shadow: 0 0 0 2.5px var(--accent), 0 6px 14px rgba(0,0,0,0.5);
    }
    .hand-cards .uno-card.playable:hover { transform: translateY(-10px); }
    .hand-cards .uno-card.disabled { opacity: 0.55; cursor: not-allowed; }
    .btn-uno { background: var(--red); border: 2px solid var(--yellow); color: #fff; font-weight: 900; font-style: italic; }

    .sidebar { display: flex; flex-direction: column; gap: 14px; }
    .side-panel { background: var(--bg-panel); border: 1px solid var(--border); border-radius: 14px; padding: 14px; }
    .side-panel h3 {
      font-size: 0.92rem;
      color: var(--accent);
      margin-bottom: 10px;
      padding-bottom: 6px;
      border-bottom: 1px solid var(--border);
    }
    table.score-tbl { width: 100%; border-collapse: collapse; font-size: 0.86rem; }
    table.score-tbl td, table.score-tbl th { padding: 6px 4px; border-bottom: 1px solid rgba(255,255,255,0.06); text-align: left; }
    .log-feed { height: 280px; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; font-size: 0.82rem; }
    .log-entry { background: var(--bg-elevated); padding: 6px 10px; border-radius: 6px; border-left: 3px solid var(--blue); line-height: 1.4; }

    .modal {
      position: fixed;
      inset: 0;
      background: rgba(0, 0, 0, 0.82);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 16px;
      z-index: 999;
    }
    .modal.open { display: flex; }
    .modal-card {
      background: var(--bg-panel);
      border: 1px solid var(--accent);
      border-radius: 16px;
      padding: 22px;
      max-width: 400px;
      width: 100%;
      text-align: center;
    }
    .modal-card h3 { margin-bottom: 8px; }
    .modal-card p { font-size: 0.88rem; color: var(--text-muted); margin-bottom: 16px; line-height: 1.5; }
    .color-choices { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .color-btn { padding: 14px; color: #fff; font-weight: 800; border: 1px solid rgba(255,255,255,0.3); }
    .hidden { display: none !important; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <div class="brand-mark">UNO</div>
      <div>
        <div class="brand-title">OFFICIAL PYTHON MULTIPLAYER EDITION</div>
        <div class="brand-sub">กติกาสากล 108 ใบ • เล่นข้ามโทรศัพท์ผ่านรหัสห้อง</div>
      </div>
    </div>
    <div id="headerRoomInfo" class="hidden" style="display:flex; align-items:center; gap:10px;">
      <span style="font-size:0.85rem; color:var(--text-muted);">รหัสห้อง: <strong id="topRoomCode" style="color:var(--accent);"></strong></span>
      <button class="btn-secondary" style="padding:6px 12px; font-size:0.82rem;" onclick="leaveRoom()">ออกจากห้อง</button>
    </div>
  </header>

  <div class="container">
    <!-- Home View -->
    <div id="homeView">
      <div class="lobby-grid">
        <div class="card-box">
          <h2>สร้างห้องแข่งขันใหม่ (สำหรับหัวหน้าห้อง)</h2>
          <p>สร้างห้องส่วนตัวเพื่อรับรหัสห้อง 6 หลัก และส่งลิงก์ให้เพื่อนเข้าร่วมจากโทรศัพท์แต่ละเครื่อง</p>
          <div class="form-group">
            <label>ชื่อผู้เล่นของคุณ</label>
            <input type="text" id="createName" placeholder="ระบุชื่อของคุณ" maxlength="18" />
          </div>
          <div class="form-group">
            <label>คะแนนเป้าหมายตามกติกาสากล</label>
            <select id="createTargetScore">
              <option value="200">200 คะแนน (เล่นเร็ว)</option>
              <option value="500" selected>500 คะแนน (มาตรฐานสากล)</option>
            </select>
          </div>
          <button class="btn-primary" style="width:100%;" onclick="createRoom()">สร้างห้องแข่งขัน</button>
        </div>

        <div class="card-box">
          <h2>เข้าร่วมห้องของเพื่อน</h2>
          <p>กรอกรหัสห้อง 6 หลักที่ได้รับจากเพื่อนเพื่อเข้าสู่โต๊ะแข่งขันเดียวกัน</p>
          <div class="form-group">
            <label>ชื่อผู้เล่นของคุณ</label>
            <input type="text" id="joinName" placeholder="ระบุชื่อของคุณ" maxlength="18" />
          </div>
          <div class="form-group">
            <label>รหัสห้อง (Room Code)</label>
            <input type="text" id="joinCode" placeholder="เช่น A7K9P2" maxlength="6" style="text-transform:uppercase; letter-spacing:2px; font-weight:700;" />
          </div>
          <button class="btn-secondary" style="width:100%;" onclick="joinRoom()">เข้าร่วมห้อง</button>
        </div>
      </div>
    </div>

    <!-- Waiting Lobby View -->
    <div id="lobbyView" class="hidden">
      <div class="card-box">
        <div class="room-header-bar">
          <div>
            <div style="font-size:0.82rem; color:var(--text-muted); margin-bottom:4px;">รหัสห้องสำหรับให้เพื่อนกรอกเข้าเล่น</div>
            <div class="room-code-display" id="lobbyRoomCode">------</div>
          </div>
          <div style="display:flex; gap:10px; flex-wrap:wrap;">
            <button class="btn-secondary" onclick="copyInviteLink()">คัดลอกลิงก์เชิญเพื่อน</button>
            <button id="addBotBtn" class="btn-secondary hidden" onclick="addBot()">เพิ่มบอท AI</button>
            <button id="startGameBtn" class="btn-primary hidden" onclick="startGame()">เริ่มการแข่งขัน</button>
          </div>
        </div>
        <h3 style="font-size:0.95rem; margin-bottom:10px;">รายชื่อผู้เล่นในห้อง (<span id="playerCountLabel">0</span>/4 คน)</h3>
        <div class="seat-list" id="lobbySeatList"></div>
        <p style="margin-bottom:0;">กำลังรอหัวหน้าห้องกดเริ่มเกม (รองรับผู้เล่น 2–4 คน)</p>
      </div>
    </div>

    <!-- Active Game View -->
    <div id="gameView" class="hidden">
      <div class="game-layout">
        <div class="board-table">
          <div class="opponents-strip" id="opponentsStrip"></div>

          <div class="center-zone">
            <div class="meta-bar">
              <span>รอบที่ <strong id="uiRound">1</strong></span>
              <span>|</span>
              <span>ทิศทาง: <strong id="uiDirection">ตามเข็ม</strong></span>
              <span>|</span>
              <span>สีปัจจุบัน: <span class="color-indicator" id="uiColorDot"></span> <strong id="uiColorName">-</strong></span>
            </div>

            <div class="piles">
              <div class="deck-box" onclick="sendAction('DRAW_CARD')">
                <div class="uno-card">
                  <div class="uno-card-inner">
                    <div class="oval"><div class="val-center">UNO</div></div>
                  </div>
                </div>
                <div class="deck-label">กองจั่ว (<span id="uiDrawCount">0</span>)</div>
              </div>
              <div id="uiTopDiscard"></div>
            </div>

            <div id="uiTurnStatus" style="font-weight:700; color:var(--accent); font-size:0.95rem; text-align:center;"></div>
          </div>

          <div class="hand-panel" id="myHandPanel">
            <div class="hand-toolbar">
              <div>
                <strong id="myPlayerName">คุณ</strong>
                <span style="font-size:0.84rem; color:var(--text-muted); margin-left:6px;">(<span id="myCardCount">0</span> ใบ)</span>
                <span id="myUnoBadge" class="uno-status hidden" style="margin-left:6px;">UNO!</span>
              </div>
              <div style="display:flex; gap:8px; flex-wrap:wrap;">
                <button id="btnDraw" onclick="sendAction('DRAW_CARD')">จั่วไพ่ (+1)</button>
                <button id="btnPass" class="hidden" onclick="sendAction('PASS_TURN')">ผ่านตา</button>
                <button id="btnUno" class="btn-uno" onclick="sendAction('CALL_UNO')">UNO!</button>
              </div>
            </div>
            <div class="hand-cards" id="myHandCards"></div>
          </div>
        </div>

        <div class="sidebar">
          <div class="side-panel">
            <h3>ตารางคะแนนสากล (เป้าหมาย <span id="uiTargetScore">500</span>)</h3>
            <table class="score-tbl">
              <thead><tr><th>ผู้เล่น</th><th style="text-align:right;">คะแนน</th></tr></thead>
              <tbody id="uiScoreBody"></tbody>
            </table>
          </div>
          <div class="side-panel">
            <h3>บันทึกการแข่งขัน</h3>
            <div class="log-feed" id="uiLogFeed"></div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <!-- Color Modal -->
  <div class="modal" id="colorModal">
    <div class="modal-card">
      <h3>เลือกสีสำหรับไพ่ Wild</h3>
      <p>กรุณากำหนดสีใหม่สำหรับผู้เล่นคนถัดไป</p>
      <div class="color-choices">
        <button class="color-btn bg-red" onclick="confirmWildColor('red')">สีแดง (RED)</button>
        <button class="color-btn bg-yellow" onclick="confirmWildColor('yellow')">สีเหลือง (YELLOW)</button>
        <button class="color-btn bg-green" onclick="confirmWildColor('green')">สีเขียว (GREEN)</button>
        <button class="color-btn bg-blue" onclick="confirmWildColor('blue')">สีน้ำเงิน (BLUE)</button>
      </div>
    </div>
  </div>

  <!-- Challenge Modal -->
  <div class="modal" id="challengeModal">
    <div class="modal-card">
      <h3>ถูกโจมตีด้วยไพ่ Wild Draw Four (+4)</h3>
      <p id="challengeText"></p>
      <div style="display:flex; gap:10px; justify-content:center;">
        <button class="btn-primary" onclick="sendAction('CHALLENGE', { do_challenge: true })">ท้าตรวจสอบ (Challenge)</button>
        <button class="btn-secondary" onclick="sendAction('CHALLENGE', { do_challenge: false })">ยอมรับและจั่ว 4 ใบ</button>
      </div>
    </div>
  </div>

  <!-- Result Modal -->
  <div class="modal" id="resultModal">
    <div class="modal-card">
      <h3 id="resultTitle">สรุปผลการแข่งขัน</h3>
      <p id="resultDesc"></p>
      <button id="resultNextBtn" class="btn-primary" onclick="sendAction('NEXT_ROUND')">เริ่มรอบถัดไป</button>
    </div>
  </div>

  <script>
    const COLOR_TH = { red: "สีแดง", yellow: "สีเหลือง", green: "สีเขียว", blue: "สีน้ำเงิน" };
    const COLOR_HEX = { red: "#d92323", yellow: "#eab308", green: "#16a34a", blue: "#1d4ed8" };

    let myId = sessionStorage.getItem("uno_py_pid");
    if (!myId) {
      myId = "p_" + Math.random().toString(36).substring(2, 10);
      sessionStorage.setItem("uno_py_pid", myId);
    }

    let currentCode = null;
    let state = null;
    let pollTimer = null;
    let pendingWildCardId = null;

    window.addEventListener("DOMContentLoaded", () => {
      const params = new URLSearchParams(window.location.search);
      const roomParam = params.get("room");
      if (roomParam) {
        document.getElementById("joinCode").value = roomParam.toUpperCase().slice(0, 6);
      }
      const savedCode = sessionStorage.getItem("uno_py_room");
      if (savedCode) {
        startPolling(savedCode);
      }
    });

    async function postJSON(url, body) {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      });
      const data = await res.json();
      if (!res.ok) {
        alert(data.error || "เกิดข้อผิดพลาด");
        return null;
      }
      return data;
    }

    async function createRoom() {
      const name = (document.getElementById("createName").value || "").trim() || "หัวหน้าห้อง";
      const target_score = document.getElementById("createTargetScore").value;
      const data = await postJSON("/api/create_room", { player_id: myId, name, target_score });
      if (data) {
        state = data;
        startPolling(data.code);
      }
    }

    async function joinRoom() {
      const name = (document.getElementById("joinName").value || "").trim() || "ผู้เล่น";
      const code = (document.getElementById("joinCode").value || "").trim().toUpperCase();
      if (code.length !== 6) return alert("กรุณากรอกรหัสห้อง 6 หลัก");
      const data = await postJSON("/api/join_room", { player_id: myId, name, code });
      if (data) {
        state = data;
        startPolling(data.code);
      }
    }

    function startPolling(code) {
      clearInterval(pollTimer);
      currentCode = code;
      sessionStorage.setItem("uno_py_room", code);
      render();
      pollTimer = setInterval(async () => {
        try {
          const res = await fetch(`/api/state?code=${currentCode}&player_id=${myId}`);
          if (res.ok) {
            state = await res.json();
            render();
          }
        } catch (e) {}
      }, 1000);
    }

    function leaveRoom() {
      clearInterval(pollTimer);
      sessionStorage.removeItem("uno_py_room");
      currentCode = null;
      state = null;
      showView("homeView");
      document.getElementById("headerRoomInfo").classList.add("hidden");
    }

    function copyInviteLink() {
      const url = `${window.location.origin}/?room=${currentCode}`;
      navigator.clipboard.writeText(url).then(() => {
        alert("คัดลอกลิงก์เชิญเพื่อนแล้ว ส่งให้เพื่อนเปิดบนโทรศัพท์ได้ทันที:\n" + url);
      }).catch(() => {
        prompt("คัดลอกลิงก์ด้านล่างนี้ส่งให้เพื่อน:", url);
      });
    }

    async function addBot() {
      const data = await postJSON("/api/add_bot", { code: currentCode, player_id: myId });
      if (data) { state = data; render(); }
    }

    async function startGame() {
      const data = await postJSON("/api/start_game", { code: currentCode, player_id: myId });
      if (data) { state = data; render(); }
    }

    async function sendAction(type, extra = {}) {
      const data = await postJSON("/api/action", { code: currentCode, player_id: myId, type, ...extra });
      if (data) { state = data; render(); }
    }

    function onMyCardClick(cardId, color) {
      if (color === "wild") {
        pendingWildCardId = cardId;
        document.getElementById("colorModal").classList.add("open");
      } else {
        sendAction("PLAY_CARD", { card_id: cardId });
      }
    }

    function confirmWildColor(color) {
      document.getElementById("colorModal").classList.remove("open");
      if (state && state.pending_first_wild) {
        sendAction("FIRST_WILD", { color });
      } else if (pendingWildCardId !== null) {
        const cid = pendingWildCardId;
        pendingWildCardId = null;
        sendAction("PLAY_CARD", { card_id: cid, chosen_color: color });
      }
    }

    function showView(viewId) {
      ["homeView", "lobbyView", "gameView"].forEach(id => {
        document.getElementById(id).classList.toggle("hidden", id !== viewId);
      });
    }

    function symbolOf(val) {
      if (val === "skip") return "SKIP";
      if (val === "reverse") return "REV";
      if (val === "draw2") return "+2";
      if (val === "wild") return "WILD";
      if (val === "wild4") return "+4";
      return val;
    }

    function renderCardHTML(card, cls = "", onclick = "") {
      const sym = symbolOf(card.value);
      const txtCls = card.color === "wild" ? "txt-wild" : `txt-${card.color}`;
      return `
        <div class="uno-card ${cls}" ${onclick ? `onclick="${onclick}"` : ""}>
          <div class="uno-card-inner bg-${card.color}">
            <span class="corner c-tl">${sym}</span>
            <div class="oval"><div class="val-center ${txtCls}">${sym}</div></div>
            <span class="corner c-br">${sym}</span>
          </div>
        </div>
      `;
    }

    function render() {
      if (!state) return;
      document.getElementById("headerRoomInfo").classList.remove("hidden");
      document.getElementById("topRoomCode").textContent = state.code;
      const isHost = state.host_id === myId;

      if (state.status === "lobby") {
        showView("lobbyView");
        document.getElementById("lobbyRoomCode").textContent = state.code;
        document.getElementById("playerCountLabel").textContent = state.players.length;
        document.getElementById("lobbySeatList").innerHTML = state.players.map((p, i) => `
          <div class="seat-item">
            <div>
              <strong>${i + 1}. ${p.name}</strong>
              ${p.id === myId ? '<span style="color:var(--accent); font-size:0.8rem;"> (คุณ)</span>' : ""}
            </div>
            <span class="badge ${p.id === state.host_id ? "badge-host" : ""}">
              ${p.id === state.host_id ? "หัวหน้าห้อง" : (p.is_bot ? "AI BOT" : "ผู้เล่น")}
            </span>
          </div>
        `).join("");
        document.getElementById("addBotBtn").classList.toggle("hidden", !isHost || state.players.length >= 4);
        document.getElementById("startGameBtn").classList.toggle("hidden", !isHost || state.players.length < 2);
        return;
      }

      showView("gameView");
      document.getElementById("uiRound").textContent = state.round_num;
      document.getElementById("uiTargetScore").textContent = state.target_score;
      document.getElementById("uiDirection").textContent = state.direction === 1 ? "ตามเข็ม" : "ทวนเข็ม";
      document.getElementById("uiColorDot").style.background = COLOR_HEX[state.current_color];
      document.getElementById("uiColorName").textContent = COLOR_TH[state.current_color];
      document.getElementById("uiDrawCount").textContent = state.draw_pile_count;
      document.getElementById("uiTopDiscard").innerHTML = renderCardHTML(state.top_card);

      document.getElementById("opponentsStrip").innerHTML = state.opponents.map(op => `
        <div class="opp-card ${op.is_turn ? "active" : ""}">
          <div style="font-weight:700; font-size:0.9rem;">${op.name}</div>
          <div style="font-size:0.8rem; color:var(--text-muted); margin-top:4px;">เหลือ ${op.card_count} ใบ</div>
          ${op.uno_called ? '<div class="uno-status">UNO!</div>' : ""}
          ${op.can_catch_uno ? `<button class="catch-btn" onclick="sendAction('CATCH_UNO', { target_id: '${op.id}' })">จับผิด UNO</button>` : ""}
        </div>
      `).join("");

      const turnEl = document.getElementById("uiTurnStatus");
      if (state.round_winner) {
        turnEl.textContent = `ผู้ชนะรอบนี้: ${state.round_winner.name}`;
      } else if (state.me.is_turn) {
        turnEl.textContent = "ถึงตาของคุณ — เลือกไพ่ที่เรืองแสงเพื่อลง หรือกดจั่วไพ่";
      } else {
        turnEl.textContent = `กำลังรอ ${state.active_name} ดำเนินการ...`;
      }

      document.getElementById("myHandPanel").classList.toggle("active", state.me.is_turn);
      document.getElementById("myPlayerName").textContent = state.me.name;
      document.getElementById("myCardCount").textContent = state.me.hand.length;

      const badge = document.getElementById("myUnoBadge");
      const hasUno = state.me.uno_called || state.me.pre_uno;
      badge.classList.toggle("hidden", !hasUno);
      badge.textContent = state.me.pre_uno ? "เตรียม UNO!" : "UNO!";

      document.getElementById("btnDraw").disabled = !state.me.is_turn || Boolean(state.me.drawn_card_id) || Boolean(state.pending_challenge) || Boolean(state.pending_first_wild);
      document.getElementById("btnPass").classList.toggle("hidden", !(state.me.is_turn && state.me.drawn_card_id));

      document.getElementById("myHandCards").innerHTML = state.me.hand.map(card => {
        const playable = state.me.playable_ids.includes(card.id);
        return renderCardHTML(
          card,
          playable ? "playable" : "disabled",
          playable ? `onMyCardClick(${card.id}, '${card.color}')` : ""
        );
      }).join("");

      document.getElementById("uiScoreBody").innerHTML = state.players.map(p => `
        <tr><td>${p.name}</td><td style="text-align:right; font-weight:700;">${p.score}</td></tr>
      `).join("");

      const logFeed = document.getElementById("uiLogFeed");
      logFeed.innerHTML = state.logs.map(msg => `<div class="log-entry">${msg}</div>`).join("");
      logFeed.scrollTop = logFeed.scrollHeight;

      document.getElementById("colorModal").classList.toggle("open", Boolean(state.pending_first_wild && state.me.is_turn));

      const chModal = document.getElementById("challengeModal");
      if (state.pending_challenge && state.pending_challenge.target_id === myId) {
        document.getElementById("challengeText").textContent =
          `${state.pending_challenge.suspect_name} ลงไพ่ Wild +4 หากคุณคิดว่าเขามีไพ่ "${COLOR_TH[state.pending_challenge.prev_color]}" อยู่ในมือ สามารถกดท้าตรวจสอบได้ (หากท้าพลาดจะถูกปรับจั่ว 6 ใบ)`;
        chModal.classList.add("open");
      } else {
        chModal.classList.remove("open");
      }

      const resModal = document.getElementById("resultModal");
      if (state.round_winner) {
        if (state.match_winner) {
          document.getElementById("resultTitle").textContent = `ผู้ชนะการแข่งขัน: ${state.match_winner}`;
          document.getElementById("resultDesc").textContent = `ทำคะแนนสะสมครบ ${state.target_score} คะแนนตามกติกาสากลแล้ว`;
          document.getElementById("resultNextBtn").textContent = "กลับสู่หน้าหลัก";
          document.getElementById("resultNextBtn").onclick = leaveRoom;
        } else {
          document.getElementById("resultTitle").textContent = `ผู้ชนะรอบที่ ${state.round_num}: ${state.round_winner.name}`;
          document.getElementById("resultDesc").textContent =
            `ได้รับ +${state.round_winner.round_score} คะแนน (คะแนนรวม ${state.round_winner.total_score} / ${state.target_score})`;
          document.getElementById("resultNextBtn").classList.toggle("hidden", !isHost);
        }
        resModal.classList.add("open");
      } else {
        resModal.classList.remove("open");
      }
    }
  </script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
