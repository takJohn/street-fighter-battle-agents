-- Super Street Fighter II Turbo (ssf2t) Arcade Mode Training Harness — Gemini Ken
local machine = manager.machine
local mem = machine.devices[":maincpu"].spaces["program"]
local ioports = machine.ioport

local p1_names = {
    "P1_JOYSTICK_LEFT", "P1_JOYSTICK_RIGHT", "P1_JOYSTICK_UP", "P1_JOYSTICK_DOWN",
    "P1_BUTTON1", "P1_BUTTON2", "P1_BUTTON3", "P1_BUTTON4", "P1_BUTTON5", "P1_BUTTON6"
}
local ctrl = {}
local coin1, start1 = nil, nil

for _, port in pairs(ioports.ports) do
    for _, field in pairs(port.fields) do
        local tok = ioports:input_type_to_token(field.type, field.player)
        if tok == "COIN1" then coin1 = field end
        if tok == "START1" or tok == "P1_START" then start1 = field end
        for i, name in ipairs(p1_names) do
            if tok == name then ctrl[i] = field end
        end
    end
end

local BITS = {
    left=1, right=2, up=4, down=8,
    lp=16, mp=32, hp=64, lk=128, mk=256, hk=512
}

local function set_mask(mask)
    for i = 1, 10 do
        if ctrl[i] then
            ctrl[i]:set_value(math.floor(mask / (2 ^ (i - 1))) % 2)
        end
    end
end

local function compile(steps, facing_right)
    local fwd = facing_right and "right" or "left"
    local back = facing_right and "left" or "right"
    local masks = {}
    for _, s in ipairs(steps) do
        local m = 0
        for _, k in ipairs(s[2]) do
            if k == "forward" then k = fwd
            elseif k == "back" then k = back end
            m = m + (BITS[k] or 0)
        end
        for _ = 1, s[1] do
            masks[#masks + 1] = m
        end
    end
    return masks
end

local function fighter(base)
    local hp = mem:read_i16(base + 0x2a)
    return {
        x = mem:read_i16(base + 6),
        y = mem:read_i16(base + 10),
        hp = math.max(0, math.min(144, hp)),
        raw_hp = hp,
        face = mem:read_u8(base + 0x12),
        mode = mem:read_u8(base + 3),
    }
end

local function hadouken(str) return {{2,{"down"}}, {2,{"down","forward"}}, {3,{"forward",str or "hp"}}} end
local function dp(str) return {{2,{"forward"}}, {2,{"down"}}, {4,{"down","forward",str or "mp"}}} end
local function crmk_fb(str) return {{3,{"down","mk"}}, {2,{"down","forward"}}, {3,{"forward",str or "hp"}}} end
local function crossup_hk_fb() return {{6,{"forward","up"}}, {16,{"forward"}}, {8,{"hk"}}, {4,{"down"}}, {3,{"down","mk"}}, {2,{"down","forward"}}, {3,{"forward","hp"}}} end
local function blk(n) return {{n or 18, {"down","back"}}} end
local function concat(...)
    local out = {}
    for _, t in ipairs({...}) do
        for _, v in ipairs(t) do out[#out + 1] = v end
    end
    return out
end

local frame = 0
local in_round = false
local right_code = nil
local plan = {}
local cursor = 1
local busy_until = 0
local cur_label = ""
local move_count = 0
local rounds_played = 0
local rounds_won = 0
local rounds_lost = 0
local match_p1_w, match_p2_w = 0, 0
local stages_cleared = 0
local prev_p1_hp, prev_p2_hp = 144, 144
local prev_me_mode = 0
local stats = {}

local function record_stat(label, dealt, taken)
    if label == "" then return end
    if not stats[label] then stats[label] = {uses=0, dealt=0, taken=0} end
    stats[label].dealt = stats[label].dealt + dealt
    stats[label].taken = stats[label].taken + taken
end

local function stand_blk(n) return {{n or 14, {"back"}}} end

local function decide(me, opp, dx, exited_blockstun)
    local opp_air = opp.y > 55
    local me_air = me.y > 45

    -- 1. Anti-Air MP Shoryuken on deep jump-ins (proven +32 to +40 net!)
    if opp.y > 78 and dx < 88 and not me_air then
        return "ANTI-AIR MP DP", concat(dp("mp"), blk(18)), 26

    -- 2. HIGH/LOW SMART GUARD: Jump-ins are OVERHEADS in SF2 — MUST stand-block ("back")!
    elseif opp_air and dx < 160 and not me_air then
        return "STAND-BLOCK OVERHEAD", stand_blk(12), 10

    -- 3. Post-blockstun punishes (proven +80 & +34 net!)
    elseif exited_blockstun and not me_air then
        if dx < 68 then
            return "POST-BLOCK cr.MK FB", concat(crmk_fb("hp"), blk(18)), 24
        elseif dx <= 135 then
            return "POST-BLOCK MAX SWEEP", concat({{4,{"down","hk"}}}, blk(18)), 22
        else
            return "POST-BLOCK STEP -> FB", concat({{8,{"forward"}}}, hadouken("hp"), blk(18)), 28
        end

    -- 4. Far range (dx > 145): Fast HP Hadouken -> crouch guard
    elseif dx > 145 then
        return "BLK -> HP HADOUKEN", concat(blk(12), hadouken("hp"), blk(20)), 32

    -- 5. Mid range (68 <= dx <= 145): Proven +15 net BLK -> MAX SWEEP + safe cr.MK xx FB
    elseif dx >= 68 then
        local v = move_count % 3
        if v == 0 or v == 1 then
            return "BLK -> MAX SWEEP", concat(blk(14), {{4,{"down","hk"}}}, blk(20)), 32
        else
            return "BLK -> cr.MK xx HP FB", concat(blk(14), crmk_fb("hp"), blk(20)), 34
        end

    -- 6. Close range (dx < 68): Tight crouch-block -> Sweep or MP DP
    else
        local v = move_count % 3
        if v == 0 then
            return "BLK -> CLOSE SWEEP", concat(blk(16), {{4,{"down","hk"}}}, blk(20)), 34
        elseif v == 1 then
            return "BLK -> REVERSAL MP DP", concat(blk(16), dp("mp"), blk(20)), 36
        else
            return "BLK -> cr.MK xx HP FB", concat(blk(16), crmk_fb("hp"), blk(20)), 36
        end
    end
end

local function tick()
    frame = frame + 1
    local a, b = fighter(0xff844e), fighter(0xff884e)
    local clk_bcd = mem:read_u8(0xff8dce)
    local clk = math.floor(clk_bcd / 16) * 10 + clk_bcd % 16
    local gs = mem:read_u16(0xff8008)

    if not in_round then
        set_mask(0)
        if coin1 then coin1:set_value(0) end
        if start1 then start1:set_value(0) end

        if (gs == 8 or gs == 10) and clk == 99 and a.hp == 144 and b.hp == 144 then
            in_round = true
            right_code = (a.x <= b.x) and a.face or b.face
            prev_p1_hp, prev_p2_hp = 144, 144
            prev_me_mode = a.mode
            plan, cursor, busy_until, cur_label = {}, 1, 0, ""
            rounds_played = rounds_played + 1
        else
            local m = frame % 240
            if frame > 300 then
                if m >= 10 and m <= 18 and coin1 then coin1:set_value(1)
                elseif m >= 40 and m <= 48 and start1 then start1:set_value(1)
                elseif m >= 80 and m <= 86 then set_mask(BITS.right)
                elseif m >= 110 and m <= 116 then set_mask(BITS.lp)
                elseif m >= 150 and m <= 156 then set_mask(BITS.lp)
                end
            end
        end
        return
    end

    local dealt = math.max(0, prev_p2_hp - b.hp)
    local taken = math.max(0, prev_p1_hp - a.hp)
    if dealt > 0 or taken > 0 then
        record_stat(cur_label, dealt, taken)
    end
    prev_p1_hp, prev_p2_hp = a.hp, b.hp

    if gs == 12 then
        in_round = false
        set_mask(0)
        local won = a.raw_hp > b.raw_hp
        if won then
            rounds_won = rounds_won + 1
            match_p1_w = match_p1_w + 1
        else
            rounds_lost = rounds_lost + 1
            match_p2_w = match_p2_w + 1
        end
        local tag = ""
        if match_p1_w >= 2 then
            stages_cleared = stages_cleared + 1
            tag = string.format(" *** STAGE %d CLEARED! ***", stages_cleared)
            match_p1_w, match_p2_w = 0, 0
        elseif match_p2_w >= 2 then
            tag = " (match lost, continuing)"
            match_p1_w, match_p2_w = 0, 0
        end
        print(string.format("[R%02d] %s | Ken=%3d CPU=%3d t=%2d | Rounds %dW-%dL | Stages=%d%s",
            rounds_played, won and "WIN " or "LOSS", a.hp, b.hp, clk, rounds_won, rounds_lost, stages_cleared, tag))
        if rounds_played >= 12 then
            print("=== ARCADE TRAINING SUMMARY (12 rounds) ===")
            for k, v in pairs(stats) do
                print(string.format("  %-24s uses=%3d dealt=%4d taken=%4d net=%+4d",
                    k, v.uses, v.dealt, v.taken, v.dealt - v.taken))
            end
            machine:exit()
        end
        return
    end

    local exited_blockstun = (prev_me_mode == 14 and (a.mode == 0 or a.mode == 2))
    prev_me_mode = a.mode

    local dx = math.abs(a.x - b.x)
    local opp_air = b.y > 55
    local me_air = a.y > 45
    local emergency_aa = b.y > 78 and not me_air and dx < 88 and cur_label ~= "ANTI-AIR MP DP" and (busy_until - frame) > 8
    local emergency_high_blk = opp_air and not me_air and dx < 160 and cur_label ~= "ANTI-AIR MP DP" and cur_label ~= "STAND-BLOCK OVERHEAD"

    if frame >= busy_until or emergency_aa or emergency_high_blk or exited_blockstun then
        move_count = move_count + 1
        local label, steps, commit = decide(a, b, dx, exited_blockstun)
        local facing_right = (a.face == right_code)
        plan = compile(steps, facing_right)
        cursor = 1
        busy_until = frame + commit
        cur_label = label
        if not stats[label] then stats[label] = {uses=0, dealt=0, taken=0} end
        stats[label].uses = stats[label].uses + 1
    end

    set_mask(plan[cursor] or 0)
    cursor = cursor + 1
end

_G.sf2_train_sub = emu.add_machine_frame_notifier(tick)
print("ST Ken Arcade Mode Trainer v4 loaded!")
