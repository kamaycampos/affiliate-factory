#!/usr/bin/env python3
"""On the Oracle server (systemd timer hq-grow, every 15 min): if Factory HQ got a smaller free size,
ask Oracle to grow it to the full Always Free size, 4 cores / 24 GB. Oracle reboots it (about 2 minutes);
Docker brings HQ back. Stops trying once it is full size. Free: stays inside the Always Free limits."""
import json, os, sys, urllib.request
import oci

os.environ.setdefault("SUPPRESS_LABEL_WARNING", "True")
LOG = "/srv/hq/grow.log"


def log(msg):
    import time
    open(LOG, "a").write(time.strftime("%Y-%m-%d %H:%M ") + msg + "\n")


req = urllib.request.Request("http://169.254.169.254/opc/v2/instance/", headers={"Authorization": "Bearer Oracle"})
me = json.load(urllib.request.urlopen(req, timeout=10))
cfg = oci.config.from_file("/srv/hq/oci/config")
cp = oci.core.ComputeClient(cfg)
inst = cp.get_instance(me["id"]).data
if inst.shape_config.ocpus >= 4:
    os.system("systemctl disable --now hq-grow.timer >/dev/null 2>&1")
    log("full size (4 cores / 24 GB): timer off")
    sys.exit(0)
try:
    cp.update_instance(inst.id, oci.core.models.UpdateInstanceDetails(
        shape_config=oci.core.models.UpdateInstanceShapeConfigDetails(ocpus=4, memory_in_gbs=24)))
    log("GROWING from %s cores to 4 cores / 24 GB (Oracle reboots it)" % inst.shape_config.ocpus)
except oci.exceptions.ServiceError as e:
    log("not yet: %s %s" % (e.status, e.message))
