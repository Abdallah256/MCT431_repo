Five benchmark fault runs of 30 Nov 2026 that were repeated. The original files are kept here, unchanged.

Reason (decided from the gateway log, not from the numbers): a board was not working during the run.
  15:58:07  the laptop's charger was disconnected (Windows event log)
  15:58:21  last heartbeat of ESP32 A. Its serial port stayed open without any error.
  15:58:23  ESP32 B's MQTT connection was lost and came back at 15:58:24.
  16:15:29  ESP32 A's cable was plugged in again; 16:16:16 its EN button was pressed.

  mqtt1   64 B 10/s rep 2 omit        462 of 480 answers (B's connection lost during the run)
  serial  64 B 10/s rep 3 omit          0 of 480 answers (A silent)
  serial  64 B 10/s rep 1 duplicate     0 of 500 answers (A silent)
  serial  64 B 10/s rep 2 duplicate     0 of 500 answers (A silent)
  serial  64 B 10/s rep 3 duplicate    56 of 500 answers (A came back during the run)

NOT repeated: the normal runs that lost or delayed messages because of the Wi-Fi channel, for example
MQTT QoS 0, 16 B, 10/s, repetition 2 (427 of 500; B lost its MQTT connection at 15:15:58 after a burst of
TCP retransmissions, see the capture). Losses caused by the radio channel are part of what the benchmark
measures, so removing them would make the Wi-Fi protocols look better than they are.

Runs between 15:58 and 16:38 were made while the laptop ran on its battery.
