-- Wireshark dissector for the gateway <-> ESP32 B messages on TCP port 5000.
-- Each message is a 2-byte big-endian length, then that many bytes of ASCII text, e.g. "JOB 1101".
-- Without it Wireshark shows them only as raw "Data" bytes, with an empty Info column, so its graphs
-- (Statistics > Flow Graph, I/O Graphs) cannot show them by name.
--
-- Install: copy this file into Wireshark's personal Lua plugins folder
-- (Help > About Wireshark > Folders > Personal Lua Plugins), then Analyze > Reload Lua Plugins.
-- The Info column then shows the TCP flags, the message and the TCP numbers:
--   [PSH, ACK] JOB 1101  Seq=22 Ack=40 Len=10
-- Display filters it adds: mct431   mct431.type == "JOB"   mct431.id == 1101   mct431.verdict == "FAIL"
--
-- The second part (at the end) decodes simulator.py's ESP32 A on TCP port 7000: see there.

local mct = Proto("mct431", "MCT431 gateway <-> ESP32 B")
local f_len = ProtoField.uint16("mct431.len", "Length", base.DEC)
local f_text = ProtoField.string("mct431.text", "Text")
local f_type = ProtoField.string("mct431.type", "Type")
local f_id = ProtoField.uint32("mct431.id", "Id", base.DEC)
local f_verdict = ProtoField.string("mct431.verdict", "Verdict")
mct.fields = { f_len, f_text, f_type, f_id, f_verdict }

-- The TCP header of the same packet, so the Info column (and the Flow Graph) also shows the TCP side
local tcp_flags = { { Field.new("tcp.flags.fin"), "FIN" }, { Field.new("tcp.flags.syn"), "SYN" },
                    { Field.new("tcp.flags.reset"), "RST" }, { Field.new("tcp.flags.push"), "PSH" },
                    { Field.new("tcp.flags.ack"), "ACK" } }
local tcp_seq, tcp_ack, tcp_len = Field.new("tcp.seq"), Field.new("tcp.ack"), Field.new("tcp.len")

local function value(field)
    local f = field()
    return f and tostring(f.value) or "?"
end

-- "[PSH, ACK] " and "  Seq=22 Ack=40 Len=10", like Wireshark's own TCP Info text
local function tcp_summary()
    local on = {}
    for _, flag in ipairs(tcp_flags) do
        local f = flag[1]()
        if f and f.value then on[#on + 1] = flag[2] end
    end
    return "[" .. table.concat(on, ", ") .. "] ",
        "  Seq=" .. value(tcp_seq) .. " Ack=" .. value(tcp_ack) .. " Len=" .. value(tcp_len)
end

function mct.dissector(buf, pinfo, tree)
    local off, texts = 0, {}
    while off < buf:len() do
        local left = buf:len() - off
        if left < 2 then                                   -- the length itself continues in the next segment
            pinfo.desegment_offset, pinfo.desegment_len = off, DESEGMENT_ONE_MORE_SEGMENT
            break
        end
        local n = buf(off, 2):uint()
        if left < n + 2 then                               -- the text continues in the next segment
            pinfo.desegment_offset, pinfo.desegment_len = off, n + 2 - left
            break
        end
        local text = buf(off + 2, n):string()
        local item = tree:add(mct, buf(off, n + 2)):append_text(": " .. text)
        item:add(f_len, buf(off, 2))
        item:add(f_text, buf(off + 2, n))
        local word, id, verdict = text:match("^(%S+) ?(%d*) ?(%S*)")
        if word then
            item:add(f_type, buf(off + 2, #word))
            local at = off + 3 + #word                     -- where the id starts
            if id ~= "" then item:add(f_id, buf(at, #id), tonumber(id)) end
            if word == "DONE" and verdict ~= "" then item:add(f_verdict, buf(at + #id + 1, #verdict)) end
        end
        texts[#texts + 1] = text
        off = off + n + 2
    end
    if #texts > 0 then
        local messages = table.concat(texts, " | ")
        if tostring(pinfo.cols.protocol) == "MCT431" then
            -- a second call for the same packet (the rest after a reassembled message) adds to the Info text
            pinfo.cols.info = " | " .. messages
        else
            local flags, numbers = tcp_summary()
            pinfo.cols.protocol = "MCT431"
            pinfo.cols.info = flags .. messages .. numbers
        end
    end
end

DissectorTable.get("tcp.port"):add(5000, mct)

-- ---------------------------------------------------------------------------------------------------
-- simulator.py's ESP32 A talks to the gateway over TCP port 7000 instead of the USB cable, with exactly the
-- same bytes: ATR frames wrapped in SLIP (C0 ... C0). Without this part Wireshark guesses port 7000 is a
-- protocol called "Gryphon" and shows nonsense. (With the real board this link is USB: Wireshark does not see it.)
-- Display filters it adds: mct431a   mct431a.text contains "PART"   mct431a.seq == 50   mct431a.crc_ok == false
local atr = Proto("mct431a", "MCT431 serial frame (ESP32 A, simulated)")
local a_seq = ProtoField.uint32("mct431a.seq", "Sequence number", base.DEC)
local a_len = ProtoField.uint16("mct431a.len", "Length", base.DEC)
local a_text = ProtoField.string("mct431a.text", "Text")
local a_crc = ProtoField.uint16("mct431a.crc", "CRC-16", base.HEX)
local a_crc_ok = ProtoField.bool("mct431a.crc_ok", "CRC correct")
atr.fields = { a_seq, a_len, a_text, a_crc, a_crc_ok }

-- CRC-16/CCITT, the same as crc16() in gateway.py and station_a.ino. It is loaded from text because its bit
-- operators need Lua 5.3 or newer (Wireshark 4.4 and newer); on an older Wireshark the CRC is not checked.
local crc16 = load([[return function(s)
    local crc = 0xFFFF
    for i = 1, #s do
        crc = crc ~ (s:byte(i) << 8)
        for _ = 1, 8 do
            crc = (crc & 0x8000 ~= 0) and (((crc << 1) ~ 0x1021) & 0xFFFF) or ((crc << 1) & 0xFFFF)
        end
    end
    return crc
end]])
crc16 = crc16 and crc16()

function atr.dissector(buf, pinfo, tree)
    local n, off, texts = buf:len(), 0, {}
    while off < n do
        if buf(off, 1):uint() == 0xC0 then                 -- a frame boundary
            off = off + 1
        else
            local stop = off                               -- find the C0 that ends this frame
            while stop < n and buf(stop, 1):uint() ~= 0xC0 do stop = stop + 1 end
            if stop == n then                              -- the frame continues in the next segment
                pinfo.desegment_offset, pinfo.desegment_len = off, DESEGMENT_ONE_MORE_SEGMENT
                break
            end
            local raw, bytes, esc = buf(off, stop - off), {}, false
            for i = off, stop - 1 do                       -- undo SLIP's escaping: DB DC -> C0, DB DD -> DB
                local b = buf(i, 1):uint()
                if esc then
                    bytes[#bytes + 1] = (b == 0xDC and 0xC0) or (b == 0xDD and 0xDB) or b
                    esc = false
                elseif b == 0xDB then
                    esc = true
                else
                    bytes[#bytes + 1] = b
                end
            end
            local frame = string.char(table.unpack(bytes))
            local item = tree:add(atr, raw)
            if #frame >= 10 and #frame == 10 + frame:byte(7) * 256 + frame:byte(8) then
                local seq = ((frame:byte(3) * 256 + frame:byte(4)) * 256 + frame:byte(5)) * 256 + frame:byte(6)
                local text = frame:sub(9, -3)
                local crc = frame:byte(-2) * 256 + frame:byte(-1)
                local ok = crc16 and crc16(frame:sub(1, -3)) == crc
                item:append_text(": seq=" .. seq .. " " .. text)
                item:add(a_seq, raw, seq)
                item:add(a_len, raw, #text)
                item:add(a_text, raw, text)
                item:add(a_crc, raw, crc)
                if crc16 then item:add(a_crc_ok, raw, ok) end
                texts[#texts + 1] = text .. " (seq " .. seq .. (crc16 and (ok and ", CRC ok" or ", CRC BAD") or "") .. ")"
            else
                item:append_text(": damaged frame (wrong length)")
                texts[#texts + 1] = "damaged frame"
            end
            off = stop
        end
    end
    if #texts > 0 then
        local frames = table.concat(texts, " | ")
        if tostring(pinfo.cols.protocol) == "MCT431-A" then
            pinfo.cols.info = " | " .. frames                -- the rest of a packet after a reassembled frame
        else
            -- both ends are 127.0.0.1 in a simulator capture, so say which way the frames go
            local who = pinfo.src_port == 7000 and "from A: " or "to A: "
            pinfo.cols.protocol = "MCT431-A"
            pinfo.cols.info = tcp_summary() .. who .. frames
        end
    end
end

DissectorTable.get("tcp.port"):add(7000, atr)
