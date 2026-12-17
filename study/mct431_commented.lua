-- ================================================================================================================
-- mct431_commented.lua: a copy of mct431.lua with an explanation of the whole file, of every block and of every
-- line. The CODE is exactly the same as in mct431.lua; only comment lines were added. Install only ONE of the two
-- files in Wireshark's plugin folder (both register the same names, so two copies would clash).
-- Lines starting with -- are comments: Lua ignores them.
--
-- PART 1: THE ADD-ON IN GENERAL
-- -----------------------------
-- Wireshark knows thousands of protocols, but not ours. Without help it shows a packet on port 5000 as "TCP"
-- with a few unnamed data bytes. This file is a Wireshark "dissector" (a decoder) written in Lua, the small
-- language Wireshark uses for add-ons. Wireshark runs it for every packet on our ports and it:
--   * on TCP port 5000 (gateway <-> ESP32 B): reads the 2-byte length, cuts out each message and shows it by
--     name: Protocol column "MCT431", Info column "[PSH, ACK] JOB 1101  Seq=22 Ack=40 Len=10". It adds the
--     fields mct431.type, mct431.id, mct431.verdict, ... that can be used in display filters
--     (mct431.type == "JOB") and in Statistics > Flow Graph and I/O Graphs.
--   * on TCP port 7000 (gateway <-> simulator.py's fake ESP32 A): finds each SLIP frame between C0 bytes, undoes
--     the escaping, reads the ATR header (sequence number, length), the text and the CRC, and checks the CRC.
--     Info: "from A: PART 2 (seq 4, CRC ok)". With the real board this link is a USB cable, which Wireshark
--     cannot see, so this part only matters for simulator captures.
-- A message can be split over two TCP packets, or one packet can hold several messages. The code handles both:
-- it tells Wireshark "I need more bytes" ("desegmentation") and loops over all messages in a packet.
--
-- Lua basics used here:
--   * local x = ... creates a variable visible only in this file or function.
--   * .. joins texts: "a" .. "b" = "ab".   # gives a length: #text, #list.
--   * ~= means "not equal" (Lua's version of !=).
--   * { a, b, c } is a table (Lua's list). Lists count from 1, not 0: list[1] is the first item.
--   * function name(args) ... end defines a function; if ... then ... else ... end; while ... do ... end.
--   * "x and y or z" is Lua's way to say "y if x is true, else z".
--   * obj:method(args) calls a method of obj (buf:len() = the length of buf).
-- Wireshark's Lua objects used here:
--   * Proto(name, description) = a new protocol. ProtoField = a named field of it (for filters).
--   * buf = the packet's data (a "Tvb"). buf(offset, length) = a range of it (counting from 0);
--     :uint() reads it as a number, :string() as text.
--   * pinfo = information about the packet (columns, ports). tree = the "Packet Details" pane.
--   * Field.new("tcp.seq") gives access to a field that another dissector (here TCP) already decoded.
--
-- PART 2: THE BLOCKS, IN FILE ORDER
-- ---------------------------------
--   Block 0  Description              how to install it and which filters it adds
--   Block 1  Protocol for port 5000   the protocol "mct431" and its fields
--   Block 2  TCP helpers              read TCP's flags and numbers for the Info column
--   Block 3  Dissector for port 5000  length-prefix messages -> named messages
--   Block 4  Protocol for port 7000   the protocol "mct431a" and its fields
--   Block 5  CRC-16                   the same checksum as gateway.py and station_a.ino
--   Block 6  Dissector for port 7000  SLIP + ATR frames -> text, sequence number, CRC check
--
-- PART 3 is the code: every block starts with a box, and every line has a comment just above it.
-- ================================================================================================================

-- ================================================================================================================
-- BLOCK 0 - DESCRIPTION
-- These lines were already comments in the original file: what the add-on is for, how to install it, and the
-- filters it adds.
-- ================================================================================================================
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

-- ================================================================================================================
-- BLOCK 1 - THE PROTOCOL FOR PORT 5000 AND ITS FIELDS
-- ================================================================================================================
-- Create a new protocol: its short name "mct431" (used in filters) and its long name (shown in Packet Details).
local mct = Proto("mct431", "MCT431 gateway <-> ESP32 B")
-- A field for the 2-byte length, shown as a decimal number. Filter name: mct431.len.
local f_len = ProtoField.uint16("mct431.len", "Length", base.DEC)
-- A field for the whole text of the message, e.g. "DONE 25 PASS".
local f_text = ProtoField.string("mct431.text", "Text")
-- A field for the first word: JOB, DONE, HB, RCVD, OK, BAD, CONFIG.
local f_type = ProtoField.string("mct431.type", "Type")
-- A field for the id number after the word.
local f_id = ProtoField.uint32("mct431.id", "Id", base.DEC)
-- A field for the verdict in a DONE message: PASS or FAIL.
local f_verdict = ProtoField.string("mct431.verdict", "Verdict")
-- Tell Wireshark which fields this protocol has (otherwise the filter names would not exist).
mct.fields = { f_len, f_text, f_type, f_id, f_verdict }

-- ================================================================================================================
-- BLOCK 2 - TCP HELPERS
-- To make the Info column look like Wireshark's own TCP text, the add-on reads the TCP header fields of the same
-- packet. Field.new() must be called here, when the file loads; the result is called later for each packet.
-- ================================================================================================================
-- The TCP header of the same packet, so the Info column (and the Flow Graph) also shows the TCP side
-- A list of pairs {field, short name}: the FIN flag, the SYN flag...
local tcp_flags = { { Field.new("tcp.flags.fin"), "FIN" }, { Field.new("tcp.flags.syn"), "SYN" },
                    -- ...the RST flag, the PSH flag...
                    { Field.new("tcp.flags.reset"), "RST" }, { Field.new("tcp.flags.push"), "PSH" },
                    -- ...and the ACK flag.
                    { Field.new("tcp.flags.ack"), "ACK" } }
-- Three more TCP fields: the sequence number, the acknowledgement number and the data length.
local tcp_seq, tcp_ack, tcp_len = Field.new("tcp.seq"), Field.new("tcp.ack"), Field.new("tcp.len")

-- A small helper: the value of a field in the current packet, as text.
local function value(field)
    -- Calling the field gives this packet's value, or nil (Lua's "nothing") if the packet has none.
    local f = field()
    -- If there is a value, turn it into text; otherwise "?".
    return f and tostring(f.value) or "?"
end

-- "[PSH, ACK] " and "  Seq=22 Ack=40 Len=10", like Wireshark's own TCP Info text
-- Build the two TCP parts of the Info text: "[PSH, ACK] " and "  Seq=22 Ack=40 Len=10".
local function tcp_summary()
    -- An empty list for the names of the flags that are set.
    local on = {}
    -- ipairs() walks through the list in order; _ is the position (not needed), flag is the pair {field, name}.
    for _, flag in ipairs(tcp_flags) do
        -- flag[1] is the field; calling it gives its value in this packet.
        local f = flag[1]()
        -- If the flag is set, add its name at the end of the list (#on + 1 = the next free position).
        if f and f.value then on[#on + 1] = flag[2] end
    end
    -- Lua functions can return two values. The first: the names joined with ", " inside [ ]...
    return "[" .. table.concat(on, ", ") .. "] ",
        -- ...the second: Seq, Ack and Len.
        "  Seq=" .. value(tcp_seq) .. " Ack=" .. value(tcp_ack) .. " Len=" .. value(tcp_len)
end

-- ================================================================================================================
-- BLOCK 3 - THE DISSECTOR FOR PORT 5000
-- Wireshark calls this function for every TCP packet on port 5000 that carries data. buf = the TCP data,
-- pinfo = the packet's information (columns), tree = the Packet Details pane.
-- ================================================================================================================
-- Defining mct.dissector is how Wireshark knows which function decodes the "mct431" protocol.
function mct.dissector(buf, pinfo, tree)
    -- off = where the next message starts in buf; texts = the messages found in this packet.
    local off, texts = 0, {}
    -- Repeat while there are bytes left:
    while off < buf:len() do
        -- how many bytes are left from off to the end.
        local left = buf:len() - off
        -- Not even the 2 length bytes are complete:
        if left < 2 then                                   -- the length itself continues in the next segment
            -- tell Wireshark: "start again from off, and give me at least one more TCP segment". Wireshark then joins this
            -- packet with the next one and calls the function again.
            pinfo.desegment_offset, pinfo.desegment_len = off, DESEGMENT_ONE_MORE_SEGMENT
            -- Stop for now (break leaves the while loop).
            break
        end
        -- The text length: the 2 bytes at off read as a big-endian number.
        local n = buf(off, 2):uint()
        -- The text is not complete in this packet:
        if left < n + 2 then                               -- the text continues in the next segment
            -- ask Wireshark for exactly the missing number of bytes, starting again at off.
            pinfo.desegment_offset, pinfo.desegment_len = off, n + 2 - left
            -- Stop for now.
            break
        end
        -- The text itself.
        local text = buf(off + 2, n):string()
        -- Add a "MCT431 gateway <-> ESP32 B" line to Packet Details covering this message's bytes, and add ": JOB 25"
        -- to its label.
        local item = tree:add(mct, buf(off, n + 2)):append_text(": " .. text)
        -- Under it: the length field (the 2 bytes)...
        item:add(f_len, buf(off, 2))
        -- ...and the text field.
        item:add(f_text, buf(off + 2, n))
        -- A Lua pattern splits the text: ^ = from the start, (%S+) = the word (non-space characters), " ?" = an optional
        -- space, (%d*) = the digits of the id, (%S*) = the verdict. The three results go into word, id, verdict.
        local word, id, verdict = text:match("^(%S+) ?(%d*) ?(%S*)")
        -- If the pattern matched:
        if word then
            -- the type field, covering the word's bytes.
            item:add(f_type, buf(off + 2, #word))
            -- The id starts after the 2 length bytes, the word and one space.
            local at = off + 3 + #word                     -- where the id starts
            -- If there is an id, add the id field (as a number: tonumber).
            if id ~= "" then item:add(f_id, buf(at, #id), tonumber(id)) end
            -- For DONE with a verdict, add the verdict field (it starts one space after the id).
            if word == "DONE" and verdict ~= "" then item:add(f_verdict, buf(at + #id + 1, #verdict)) end
        end
        -- Keep the text for the Info column.
        texts[#texts + 1] = text
        -- Move to the next message: 2 length bytes + n text bytes further.
        off = off + n + 2
    end
    -- If at least one complete message was found:
    if #texts > 0 then
        -- join them with " | " (one packet can carry several messages).
        local messages = table.concat(texts, " | ")
        -- If our Protocol column is already set, this is a second call for the same packet (Wireshark first gave us a
        -- message joined from two packets, and now gives us the rest of this packet):
        if tostring(pinfo.cols.protocol) == "MCT431" then
            -- a second call for the same packet (the rest after a reassembled message) adds to the Info text
            -- Wireshark protects the text written by the first call, so this text is added after it, starting with " | ".
            pinfo.cols.info = " | " .. messages
        -- First call for this packet:
        else
            -- get the TCP flags text and the TCP numbers text...
            local flags, numbers = tcp_summary()
            -- ...write "MCT431" in the Protocol column...
            pinfo.cols.protocol = "MCT431"
            -- ...and the Info column: flags, messages, numbers.
            pinfo.cols.info = flags .. messages .. numbers
        end
    end
end

-- Register the dissector: whenever TCP port 5000 appears, Wireshark hands the data to "mct".
DissectorTable.get("tcp.port"):add(5000, mct)

-- ================================================================================================================
-- BLOCK 4 - THE PROTOCOL FOR PORT 7000 (THE SIMULATED ESP32 A) AND ITS FIELDS
-- ================================================================================================================
-- ---------------------------------------------------------------------------------------------------
-- simulator.py's ESP32 A talks to the gateway over TCP port 7000 instead of the USB cable, with exactly the
-- same bytes: ATR frames wrapped in SLIP (C0 ... C0). Without this part Wireshark guesses port 7000 is a
-- protocol called "Gryphon" and shows nonsense. (With the real board this link is USB: Wireshark does not see it.)
-- Display filters it adds: mct431a   mct431a.text contains "PART"   mct431a.seq == 50   mct431a.crc_ok == false
-- A second protocol, "mct431a": one ATR frame of the serial link.
local atr = Proto("mct431a", "MCT431 serial frame (ESP32 A, simulated)")
-- The frame's 4-byte sequence number.
local a_seq = ProtoField.uint32("mct431a.seq", "Sequence number", base.DEC)
-- The text length from the frame header.
local a_len = ProtoField.uint16("mct431a.len", "Length", base.DEC)
-- The text, e.g. "PART 25".
local a_text = ProtoField.string("mct431a.text", "Text")
-- The CRC from the end of the frame, shown in hexadecimal.
local a_crc = ProtoField.uint16("mct431a.crc", "CRC-16", base.HEX)
-- true/false: does the CRC match the one we compute? (Filter mct431a.crc_ok == false finds damaged frames.)
local a_crc_ok = ProtoField.bool("mct431a.crc_ok", "CRC correct")
-- Register the fields.
atr.fields = { a_seq, a_len, a_text, a_crc, a_crc_ok }

-- ================================================================================================================
-- BLOCK 5 - CRC-16/CCITT
-- ================================================================================================================
-- CRC-16/CCITT, the same as crc16() in gateway.py and station_a.ino. It is loaded from text because its bit
-- operators need Lua 5.3 or newer (Wireshark 4.4 and newer); on an older Wireshark the CRC is not checked.
-- The CRC function is written inside a text (between [[ and ]]) and turned into code by load(). The reason:
-- it uses the bit operators ~ (XOR), << (shift) and & (and), which only exist in Lua 5.3 and newer. On an older
-- Wireshark, load() fails and gives nil instead of crashing the whole add-on.
-- What the text inside does, line by line:
--   * crc starts at 0xFFFF;
--   * for every byte of s (s:byte(i) = the number of the i-th byte), XOR it into the top half of crc;
--   * 8 times: if the top bit is 1, shift left and XOR with 0x1021, else just shift left;
--     & 0xFFFF keeps only 16 bits (Lua numbers are bigger than 16 bits);
--   * return the result.
-- It is the same calculation as crc16() in gateway.py and station_a.ino. (The explanation is here and not
-- inside the text, because anything added inside the text would change the code that load() reads.)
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
-- load() gave a "chunk" that, when run, returns the function. If load() worked, run it to get the CRC function;
-- if it failed, crc16 stays nil (false) and the CRC is simply not checked.
crc16 = crc16 and crc16()

-- ================================================================================================================
-- BLOCK 6 - THE DISSECTOR FOR PORT 7000
-- Called for every TCP packet on port 7000 that carries data. The bytes are SLIP frames: C0, frame, C0.
-- ================================================================================================================
-- Wireshark calls atr.dissector for the "mct431a" protocol.
function atr.dissector(buf, pinfo, tree)
    -- n = the number of bytes, off = where we are, texts = the frames found.
    local n, off, texts = buf:len(), 0, {}
    -- Repeat while bytes are left:
    while off < n do
        -- a C0 byte is a frame boundary...
        if buf(off, 1):uint() == 0xC0 then                 -- a frame boundary
            -- ...skip it.
            off = off + 1
        -- Any other byte starts a frame:
        else
            -- look for the C0 that ends it, starting here...
            local stop = off                               -- find the C0 that ends this frame
            -- ...move stop forward until it reaches a C0 or the end of the data.
            while stop < n and buf(stop, 1):uint() ~= 0xC0 do stop = stop + 1 end
            -- No closing C0 in this packet: the frame continues in the next TCP segment...
            if stop == n then                              -- the frame continues in the next segment
                -- ...so ask Wireshark for one more segment, starting again at off...
                pinfo.desegment_offset, pinfo.desegment_len = off, DESEGMENT_ONE_MORE_SEGMENT
                -- ...and stop for now.
                break
            end
            -- raw = the frame bytes as they were sent (escaped); bytes = the un-escaped byte values; esc = "the previous
            -- byte was the escape byte DB".
            local raw, bytes, esc = buf(off, stop - off), {}, false
            -- Go through the frame's bytes one by one:
            for i = off, stop - 1 do                       -- undo SLIP's escaping: DB DC -> C0, DB DD -> DB
                -- the byte's value.
                local b = buf(i, 1):uint()
                -- After an escape byte:
                if esc then
                    -- DC means C0, DD means DB; anything else is kept as it is.
                    bytes[#bytes + 1] = (b == 0xDC and 0xC0) or (b == 0xDD and 0xDB) or b
                    -- The escape is finished.
                    esc = false
                -- The escape byte DB itself:
                elseif b == 0xDB then
                    -- remember it and store nothing.
                    esc = true
                -- A normal byte:
                else
                    -- store it as it is.
                    bytes[#bytes + 1] = b
                end
            end
            -- Turn the list of byte values into one Lua string of bytes (table.unpack hands all values to string.char).
            local frame = string.char(table.unpack(bytes))
            -- Add a "MCT431 serial frame" line to Packet Details, covering the raw bytes.
            local item = tree:add(atr, raw)
            -- A valid frame is at least 10 bytes and exactly 10 + the text length (bytes 7 and 8, counting from 1 as Lua
            -- does).
            if #frame >= 10 and #frame == 10 + frame:byte(7) * 256 + frame:byte(8) then
                -- The sequence number from bytes 3-6, most significant first (each * 256 shifts one byte to the left).
                local seq = ((frame:byte(3) * 256 + frame:byte(4)) * 256 + frame:byte(5)) * 256 + frame:byte(6)
                -- The text: from byte 9 up to the third-last byte (negative positions count from the end).
                local text = frame:sub(9, -3)
                -- The CRC: the last two bytes.
                local crc = frame:byte(-2) * 256 + frame:byte(-1)
                -- ok = true when the CRC computed over everything before the CRC equals the CRC in the frame.
                local ok = crc16 and crc16(frame:sub(1, -3)) == crc
                -- Add ": seq=4 PART 2" to the line's label.
                item:append_text(": seq=" .. seq .. " " .. text)
                -- The sequence number field...
                item:add(a_seq, raw, seq)
                -- ...the length field...
                item:add(a_len, raw, #text)
                -- ...the text field...
                item:add(a_text, raw, text)
                -- ...the CRC field...
                item:add(a_crc, raw, crc)
                -- ...and the "CRC correct" field, if the CRC could be checked.
                if crc16 then item:add(a_crc_ok, raw, ok) end
                -- For the Info column: "PART 2 (seq 4, CRC ok)" (or "CRC BAD"; nothing about the CRC on an old Wireshark).
                texts[#texts + 1] = text .. " (seq " .. seq .. (crc16 and (ok and ", CRC ok" or ", CRC BAD") or "") .. ")"
            -- The size does not add up:
            else
                -- say so in Packet Details...
                item:append_text(": damaged frame (wrong length)")
                -- ...and in the Info column.
                texts[#texts + 1] = "damaged frame"
            end
            -- Continue at the closing C0 (the loop then skips it).
            off = stop
        end
    end
    -- If at least one frame was found:
    if #texts > 0 then
        -- join them with " | ".
        local frames = table.concat(texts, " | ")
        -- Our Protocol column is already set: this is a second call for the same packet, as on port 5000...
        if tostring(pinfo.cols.protocol) == "MCT431-A" then
            -- ...so the new frames are added after the protected first text, starting with " | ".
            pinfo.cols.info = " | " .. frames                -- the rest of a packet after a reassembled frame
        -- First call:
        else
            -- both ends are 127.0.0.1 in a simulator capture, so say which way the frames go
            -- in a simulator capture both ends are 127.0.0.1, so use the port: sent from port 7000 means "from A".
            local who = pinfo.src_port == 7000 and "from A: " or "to A: "
            -- Protocol column: "MCT431-A".
            pinfo.cols.protocol = "MCT431-A"
            -- Info column: TCP flags, direction, frames.
            pinfo.cols.info = tcp_summary() .. who .. frames
        end
    end
end

-- Register the second dissector for TCP port 7000 (this also replaces Wireshark's wrong "Gryphon" guess).
DissectorTable.get("tcp.port"):add(7000, atr)
