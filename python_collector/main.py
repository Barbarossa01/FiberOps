import xml.etree.ElementTree as ET
from ncclient import manager

HOST = "localhost"
PORT = 830
USER = "netconf"
PASS = "netconf"

with manager.connect(
    host=HOST,
    port=PORT,
    username=USER,
    password=PASS,
    hostkey_verify=False,
    look_for_keys=False,
    allow_agent=False,
) as m:
    # m.get() retrieves BOTH running config (serial numbers) AND operational state (power, status, alarms)
    response = m.get(filter=("xpath", ({"pon": "urn:fiberops:pon-olt"}, "/pon:olt")))
    xml_data = response.data_xml

    # Save raw XML snapshot
    with open(f"{HOST}_olt.xml", "w", encoding="utf-8") as f:
        f.write(xml_data)

    # Parse and display ONT telemetry & alarms
    ns = {"pon": "urn:fiberops:pon-olt"}
    root = ET.fromstring(xml_data)

    for port in root.findall(".//pon:pon-port", ns):
        port_id = port.findtext("pon:port-id", default="", namespaces=ns)
        oper = port.findtext("pon:oper-status", default="unknown", namespaces=ns)
        print(f"\n=== PON Port {port_id} (Status: {oper}) ===")

        for ont in port.findall("pon:ont", ns):
            ont_id = ont.findtext("pon:ont-id", default="", namespaces=ns)
            sn = ont.findtext("pon:serial-number", default="", namespaces=ns)
            status = ont.findtext("pon:status", default="unknown", namespaces=ns)
            rx = ont.findtext("pon:rx-optical-power", default="N/A", namespaces=ns)
            print(f"  ONT {ont_id} | SN: {sn} | Status: {status} | Rx Power: {rx} dBm")

            for alarm in ont.findall("pon:active-alarm", ns):
                a_type = alarm.findtext("pon:alarm-type", default="", namespaces=ns)
                sev = alarm.findtext("pon:severity", default="", namespaces=ns)
                desc = alarm.findtext("pon:description", default="", namespaces=ns)
                print(f"    [ALARM - {sev.upper()}] {a_type}: {desc}")