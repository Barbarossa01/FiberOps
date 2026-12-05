import xml.etree.ElementTree as ET
from ncclient import manager
import json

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
        print_PON_port = {"PON Port": port_id, "Status": oper}
        json_PON = json.dumps(print_PON_port, indent=2)
        print(json_PON)
        for ont in port.findall("pon:ont", ns):
            ont_id = ont.findtext("pon:ont-id", default="", namespaces=ns)
            sn = ont.findtext("pon:serial-number", default="", namespaces=ns)
            status = ont.findtext("pon:status", default="unknown", namespaces=ns)
            rx = ont.findtext("pon:rx-optical-power", default="N/A", namespaces=ns)
            print_ont = {"ONT_ID" : ont_id, 
                         "SN": sn, 
                         "Status": status, 
                         "Rx Power (dBm)": rx
                         } 
            json_output = json.dumps(print_ont, indent=2)
            print(json_output)

            for alarm in ont.findall("pon:active-alarm", ns):
                a_type = alarm.findtext("pon:alarm-type", default="", namespaces=ns)
                sev = alarm.findtext("pon:severity", default="", namespaces=ns)
                desc = alarm.findtext("pon:description", default="", namespaces=ns)
                #print(f"    [ALARM - {sev.upper()}] {a_type}: {desc}")
                alarm_json = {"ALARM": {"Severity": sev, "Type": a_type, "Description": desc}}
                json_alarm = json.dumps(alarm_json, indent=2)
                print(json_alarm)

# output in json 
# === {"PON Port 0/1"} { {"Status"}: {"up"}}) ===
#  {"device_name"} : {"ONT 1"} | {"SN"} : {"HWTC11223344"} | {"Status"}: {"active"} | {"Rx Power (dBm)"}: {-18.45} 
#  {"device_name"} : {"ONT 2"} | {"SN"} : {"ALCL99887766"} | {"Status"}: {"active"} | {"Rx Power (dBm)"}: {-28.9}
#    [ALARM - MAJOR] low-rx-power: Optical signal degraded below -27.00 dBm

#=== {"PON Port 0/2"} {"Status"}: {"up"}) ===
#  {"device_name"} : {"ONT 1"} | {"SN"}: "{ZTEG55667788"} | {"Status"}: {"los"} | {"Rx Power dBm"}: {-40.0} 
#    {"ALARM"} : {"CRITICAL"} {"los"}: {"Loss of optical signal on fiber drop"}

