import xml.etree.ElementTree as ET
from ncclient import manager
import json
import requests
import docker
import psutil

HOST = "localhost"
PORT = 830
USER = "netconf"
PASS = "netconf"

""" with manager.connect(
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
    pon_list = []
    for port in root.findall(".//pon:pon-port", ns):
        port_id = port.findtext("pon:port-id", default="", namespaces=ns)
        oper = port.findtext("pon:oper-status", default="unknown", namespaces=ns)
        current_PON_port = {"PON Port": port_id, "Status": oper, "ONT_list": []}

        for ont in port.findall("pon:ont", ns):
            ont_id = ont.findtext("pon:ont-id", default="", namespaces=ns)
            sn = ont.findtext("pon:serial-number", default="", namespaces=ns)
            status = ont.findtext("pon:status", default="unknown", namespaces=ns)
            rx = ont.findtext("pon:rx-optical-power", default="N/A", namespaces=ns)
            current_ont = {"ONT_ID" : ont_id, 
                         "SN": sn, 
                         "Status": status, 
                         "Rx Power (dBm)": rx,
                         "alarm_list": []
                         } 
            for alarm in ont.findall("pon:active-alarm", ns):
                a_type = alarm.findtext("pon:alarm-type", default="", namespaces=ns)
                sev = alarm.findtext("pon:severity", default="", namespaces=ns)
                desc = alarm.findtext("pon:description", default="", namespaces=ns)
                current_alarm = {"ALARM": {"Severity": sev, "Type": a_type, "Description": desc}}

                current_ont["alarm_list"].append(current_alarm)
            current_PON_port["ONT_list"].append(current_ont)
        pon_list.append(current_PON_port)
    print(json.dumps(pon_list))
 """
# Pattern used above : 
# Level 0 (Root): root_list = [] (created before Loop 1)
# Level 1 (Loop 1): Create dict_A = { ..., "list_B": [] } → run Loop 2 → root_list.append(dict_A)
# Level 2 (Loop 2): Create dict_C = { ..., "list_D": [] } → run Loop 3 → dict_A["list_B"].append(dict_C)
# Level 3 (Loop 3): Create dict_E = { ... } → dict_C["list_D"].append(dict_E)


# send post to FastAPI endpoint
""" url = "http://localhost:8000/olt-telemetry"
my_data = pon_list
x = requests.post(url, json = my_data)
print(x.text)
"""

client = docker.from_env()

docker = client.containers.get("netopeer2")
#print("Name:", docker.name)
#print("Status:", docker.status)
stats = docker.stats(stream=False)
#print(stats["memory_stats"])

url = "http://localhost:8000/olt-telemetry"
my_data = stats["memory_stats"]
x = requests.post(url, json =[my_data])
print(x.status_code, x.text)