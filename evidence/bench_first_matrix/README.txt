The first complete benchmark (30 Nov 2026, 14:54 to 15:49, plus the MQTT QoS 0 fault runs): set aside and measured again.

Reason, found in our own Wireshark capture: amqtt, the MQTT broker library, forwarded every message with the QoS of the
subscription and ignored the QoS it was published with. The MQTT rule is the lower of the two. So in the runs called
"MQTT QoS 0" the gateway published with QoS 0, but the broker delivered to ESP32 B, and back from B, with QoS 1. Those
runs measured QoS 1 on the Wi-Fi link. broker.py now applies the rule, and tests/run_tests.py checks it.

The whole normal matrix was measured again and not only its MQTT QoS 0 runs: the protocols are compared back to back, so
that one busy minute on the shared Wi-Fi channel hits all of them. The fault runs of the other five protocols do not
depend on the broker's QoS and were kept.
