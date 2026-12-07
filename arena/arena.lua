-- Street Fighter II (sf2) & Super Street Fighter II Turbo (ssf2t).
local dir = assert(os.getenv("SF2_SESSION"))
local width = tonumber(assert(os.getenv("SF2_FRAMES")))
local turns = os.getenv("SF2_MODE") == "turn"
local live = os.getenv("SF2_MODE") == "live"
local machine = manager.machine
local PROFILES = {
    sf2      = { p1 = 0xff83c6, p2 = 0xff86c6, clock = 0xff8ace, proj_base = 0xff938a, proj_stride = 0xc0, proj_count = 8, char_off = 0x291, super_off = nil,   dizzy_off = nil },
    ssf2t    = { p1 = 0xff844e, p2 = 0xff884e, clock = 0xff8dce, proj_base = 0xff97a2, proj_stride = 0xc0, proj_count = 8, char_off = 0x391, super_off = 0x2b4, dizzy_off = 0x1f2 },
    ssf2tu   = { p1 = 0xff844e, p2 = 0xff884e, clock = 0xff8dce, proj_base = 0xff97a2, proj_stride = 0xc0, proj_count = 8, char_off = 0x391, super_off = 0x2b4, dizzy_off = 0x1f2 },
    ssf2xj   = { p1 = 0xff844e, p2 = 0xff884e, clock = 0xff8dce, proj_base = 0xff97a2, proj_stride = 0xc0, proj_count = 8, char_off = 0x391, super_off = 0x2b4, dizzy_off = 0x1f2 },
    ssf2xjr1 = { p1 = 0xff844e, p2 = 0xff884e, clock = 0xff8dce, proj_base = 0xff97a2, proj_stride = 0xc0, proj_count = 8, char_off = 0x391, super_off = 0x2b4, dizzy_off = 0x1f2 },
}
local profile = assert(PROFILES[machine.system.name], "Unsupported driver: " .. tostring(machine.system.name))
local mem = machine.devices[":maincpu"].spaces["program"]
local ioports = machine.ioport
local controls = {{}, {}}
local names = {"JOYSTICK_LEFT","JOYSTICK_RIGHT","JOYSTICK_UP","JOYSTICK_DOWN",
               "BUTTON1","BUTTON2","BUTTON3","BUTTON4","BUTTON5","BUTTON6"}
for _, port in pairs(ioports.ports) do
    for _, field in pairs(port.fields) do
        local token = ioports:input_type_to_token(field.type, field.player)
        for p = 1,2 do
            for i,name in ipairs(names) do
                if token == "P"..p.."_"..name then controls[p][i] = field end
            end
        end
    end
end
for p=1,2 do
    for i=1,10 do assert(controls[p][i], "Missing P"..p.." "..names[i]) end
end

local function read(name)
    local f=io.open(dir.."/"..name,"r")
    if not f then return nil end
    local s=f:read("*a")
    f:close()
    return s
end
local function write(name, s)
    local path=dir.."/"..name
    local f=assert(io.open(path..".tmp","w"))
    assert(f:write(s)); assert(f:close()); assert(os.rename(path..".tmp",path))
end

local function fighter(base)
    local hp=mem:read_i16(base+0x2a)
    local cid = profile.char_off and mem:read_u8(base+profile.char_off) or -1
    local sup = profile.super_off and mem:read_u8(base+profile.super_off) or 0
    local diz = profile.dizzy_off and (mem:read_u8(base+profile.dizzy_off) > 0 and 1 or 0) or 0
    return {x=mem:read_i16(base+6), y=mem:read_i16(base+10),
            hp=math.max(0, math.min(144,hp)), raw_hp=hp, face=mem:read_u8(base+0x12),
            mode=mem:read_u8(base+3), sub=mem:read_u8(base+4),
            cid=cid, super=sup, dizzy=diz}
end
local function read_projectiles(rc)
    local list = {}
    if not profile.proj_base then return "-" end
    for i = 0, profile.proj_count - 1 do
        local addr = profile.proj_base + i * profile.proj_stride
        local active = mem:read_u8(addr)
        local state = mem:read_u8(addr + 2)
        if active ~= 0 and state > 0 then
            local px = mem:read_i16(addr + 6)
            local py = mem:read_i16(addr + 10)
            local pdir = (mem:read_u8(addr + 0x12) == rc) and 1 or 0
            list[#list + 1] = px .. ":" .. py .. ":" .. pdir
        end
    end
    return #list > 0 and table.concat(list, ",") or "-"
end
local frame,epoch,round=0,0,0
local total_rounds=0
local first_window=true
local wins={0,0}
local phase="setup"
local queue={{},{}}
local applied={0,0}
local index,waiting=0,false
local function set_mask(p,mask)
    for i=1,10 do controls[p][i]:set_value(math.floor(mask / 2^(i-1)) % 2) end
    applied[p]=mask
end
local function drive()
    for p=1,2 do
        local mask=queue[p][index] or 0
        set_mask(p,mask)
    end
end
local function command(id)
    id=id or epoch
    local packet=read("cmd-"..id)
    queue={{},{}}
    if packet then
        local p=0
        for line in packet:gmatch("[^\n]+") do
            p=p+1
            for n in line:gmatch("%d+") do table.insert(queue[p],tonumber(n)) end
        end
    end
    write("used-"..id,packet or ""); index=1; drive()
end
local previous_time, timeout_hp
local function update(a,b,time,game_state)
    if phase~="fighting" then
        if (game_state==8 or game_state==10) and time==99 and a.hp==144 and b.hp==144 then
            phase="fighting"; round=round+1
            timeout_hp=nil
            previous_time=time
        end
    else
        -- The fighters' RAM can change between time-up and the result screen.
        if previous_time==1 and time==0 then timeout_hp={a.hp,b.hp} end
        previous_time=time
    end
    if timeout_hp then
        a.hp,b.hp=timeout_hp[1],timeout_hp[2]
        time=0
    end
    -- Confirm the round only when the game enters its round-end sequence.
    if phase=="fighting" and game_state==12 then
        local winner=0
        local h1,h2=a.raw_hp,b.raw_hp
        if timeout_hp then h1,h2=a.hp,b.hp end
        if h1~=h2 then winner=(h1>h2) and 1 or 2 end
        if winner>0 then wins[winner]=wins[winner]+1 end
        phase="between_rounds"
        total_rounds=total_rounds+1
        write("round-"..total_rounds,table.concat({frame,round,winner,a.hp,b.hp,time,wins[1],wins[2]}," "))
        if wins[1]>=2 or wins[2]>=2 then phase="complete" end
    end
    return time
end
local history={{},{}}
local right_code=nil
local function snapshot(a,b,time)
    local row={frame,epoch,round,phase,time,wins[1],wins[2]}
    for p,v in ipairs({a,b}) do
        for _,n in ipairs({v.x,v.y,v.hp,(v.face==right_code and 1 or 0),v.mode,v.sub,applied[p]}) do row[#row+1]=n end
    end
    for p=1,2 do row[#row+1]=#history[p]>0 and table.concat(history[p],",") or "-" end
    if machine.system.name=="ssf2t" or machine.system.name=="ssf2tu" or machine.system.name=="ssf2xj" or machine.system.name=="ssf2xjr1" then
        -- Standing dizzy animation. The flag alone is also set during the fall.
        for _,entry in ipairs({{a,profile.p1},{b,profile.p2}}) do
            local v,base=entry[1],entry[2]
            row[#row+1]=(v.mode==14 and v.sub==8 and mem:read_u8(base+0x1f0)~=0) and 1 or 0
        end
    else
        row[#row+1]=0; row[#row+1]=0
    end
    for _,v in ipairs({a,b}) do row[#row+1]=v.cid..","..v.super end
    row[#row+1]=read_projectiles(right_code)
    write("obs-"..epoch,table.concat(row," ")); history={{},{}}
end
-- Both seats cross the same frame boundary via one atomically replaced packet.
local generation,receipt=0,0
local plans,cursors,seen={{},{}},{1,1},{0,0}
local previous_packet=nil
local function live_drive()
    local packet=read("live-input")
    if packet and packet~=previous_packet then
        previous_packet=packet
        local p=0
        for line in packet:gmatch("[^\n]+") do
            p=p+1
            local id,gen,observed,tail=line:match("^(%d+) (%d+) (%d+) (.*)$")
            id,gen,observed=tonumber(id),tonumber(gen),tonumber(observed)
            if id and id>seen[p] and gen==generation then
                seen[p]=id; plans[p]={}; cursors[p]=1
                for mask in tail:gmatch("%d+") do table.insert(plans[p],tonumber(mask)) end
                receipt=receipt+1
                write("used-"..receipt,table.concat({"live",p,id,observed,frame+1}," "))
            end
        end
    end
    for p=1,2 do
        set_mask(p,plans[p][cursors[p]] or 0)
        cursors[p]=cursors[p]+1
    end
end
local armed=false
local function tick()
    if waiting then return end
    frame=frame+1
    if phase=="complete" then
        if not read("rearm-"..epoch) then return end
        round=0; wins={0,0}; phase="setup"; right_code=nil
        first_window=true; queue={{},{}}; applied={0,0}; index=0
    end
    if not armed then
        if not read("arm") then return end
        armed=true
    end
    local a,b=fighter(profile.p1),fighter(profile.p2)
    local clock=mem:read_u8(profile.clock)
    local time=math.floor(clock/16)*10+clock%16
    local prior_phase=phase
    time=update(a,b,time,mem:read_u16(0xff8008))
    if round==0 then return end
    if right_code==nil then right_code=(a.x<=b.x and a.face or b.face) end
    if not first_window then
        for p=1,2 do table.insert(history[p],applied[p]) end
    end
    if phase=="complete" then
        if not turns and not live then write("used-"..epoch,"closed") end
        epoch=epoch+1
        if not live then write("used-"..epoch,"closed") end
        snapshot(a,b,time)
        for _,seat in ipairs(controls) do
            for _,field in ipairs(seat) do field:clear_value() end
        end
        return
    end
    if live then
        epoch=epoch+1
        if prior_phase~=phase then
            plans={{},{}}; cursors={1,1}
            if phase=="fighting" then generation=epoch end
        end
        snapshot(a,b,time)
        if phase=="fighting" then live_drive() else set_mask(1,0); set_mask(2,0) end
        first_window=false
        return
    end
    if first_window or index>=width then
        local old_epoch=epoch
        epoch=epoch+1; snapshot(a,b,time)
        if not first_window and not turns then
            command(old_epoch)
        end
        if turns then waiting=true; emu.pause()
        elseif first_window then index=1; drive() end
        first_window=false
    else
        index=index+1; drive()
    end
end
-- While paused frame notifiers stop, but the UI continues periodic updates.
local function poll()
    if waiting and read("ready-"..epoch) then
        command(); waiting=false; emu.unpause()
    end
end
_G.sf2_frame_subscription=emu.add_machine_frame_notifier(tick)
emu.register_periodic(poll)
if emu.register_frame_done then emu.register_frame_done(poll, "frame") end
write("lua-ready","ok")

