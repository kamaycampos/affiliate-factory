#!/usr/bin/env python3
"""Create Factory HQ's Always Free ARM server on Oracle Cloud and keep trying until it exists.

Free limits respected: ONE VM.Standard.A1.Flex (2 OCPU / 12 GB, else 1 / 6), 200 GB boot disk.
Uses ~/.oci/config (API key). Run with the OCI venv:  ~/.oci-venv/bin/python create_server.py
Prints HQ_SERVER_IP=<ip> and writes it to ./server_ip when done.
"""
import os
import sys
import time

import oci

NAME = "factory-hq"
SHAPE = "VM.Standard.A1.Flex"
# Always Free A1 = 2 OCPU / 12 GB total (Oracle docs, 2026; it was 4/24). 1/6 is easier to get;
# grow.py on the server grows it to 2/12 later. Never above 2/12: that would not be free.
SIZES = [(2, 12), (1, 6)]
PUBKEY = ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPPSdwHF4IJpGJa4uq0o3Nd2BW9keSLD4xG02gKvpvzX "
          "factory-hq-oracle")
ROUNDS = int(os.environ.get("HQ_TRIES", "2000"))
# 200 GB is the free total for ALL disks; while the 50 GB helper exists the server takes 150.
BOOT_GB = int(os.environ.get("HQ_BOOT_GB", "200"))

cfg = oci.config.from_file()
T = cfg["tenancy"]
idn = oci.identity.IdentityClient(cfg)
vn = oci.core.VirtualNetworkClient(cfg)
cp = oci.core.ComputeClient(cfg)


def log(*a):
    print(time.strftime("%H:%M"), *a, flush=True)


def call(fn, *a, **k):
    """Retry throttling / transient errors forever; raise other errors."""
    while True:
        try:
            return fn(*a, **k)
        except oci.exceptions.ServiceError as e:
            if e.status in (429, 502, 503, 504) or (e.status == 500 and "capacity" not in str(e.message).lower()):
                log("oracle busy", e.status, e.message, "- waiting 60 s")
                time.sleep(60)
                continue
            raise
        except (oci.exceptions.RequestException, oci.exceptions.ConnectTimeout) as e:
            log("network", type(e).__name__, "- waiting 60 s")
            time.sleep(60)


def first(items, **match):
    for it in items:
        if all(getattr(it, k) == v for k, v in match.items()):
            return it
    return None


def network():
    vcn = first(call(vn.list_vcns, T).data, display_name="hq-vcn", lifecycle_state="AVAILABLE")
    if not vcn:
        vcn = call(vn.create_vcn, oci.core.models.CreateVcnDetails(
            compartment_id=T, cidr_blocks=["10.0.0.0/16"], display_name="hq-vcn", dns_label="hqvcn")).data
        oci.wait_until(vn, vn.get_vcn(vcn.id), "lifecycle_state", "AVAILABLE")
    igw = first(call(vn.list_internet_gateways, T, vcn_id=vcn.id).data, lifecycle_state="AVAILABLE")
    if not igw:
        igw = call(vn.create_internet_gateway, oci.core.models.CreateInternetGatewayDetails(
            compartment_id=T, vcn_id=vcn.id, is_enabled=True, display_name="hq-igw")).data
        oci.wait_until(vn, vn.get_internet_gateway(igw.id), "lifecycle_state", "AVAILABLE")
    call(vn.update_route_table, vcn.default_route_table_id, oci.core.models.UpdateRouteTableDetails(
        route_rules=[oci.core.models.RouteRule(destination="0.0.0.0/0", destination_type="CIDR_BLOCK",
                                               network_entity_id=igw.id)]))
    tcp = lambda p: oci.core.models.IngressSecurityRule(  # noqa: E731
        source="0.0.0.0/0", protocol="6",
        tcp_options=oci.core.models.TcpOptions(destination_port_range=oci.core.models.PortRange(min=p, max=p)))
    call(vn.update_security_list, vcn.default_security_list_id, oci.core.models.UpdateSecurityListDetails(
        ingress_security_rules=[tcp(22), tcp(80), tcp(443)],
        egress_security_rules=[oci.core.models.EgressSecurityRule(destination="0.0.0.0/0", protocol="all")]))
    sub = first(call(vn.list_subnets, T, vcn_id=vcn.id).data, lifecycle_state="AVAILABLE")
    if not sub:
        sub = call(vn.create_subnet, oci.core.models.CreateSubnetDetails(
            compartment_id=T, vcn_id=vcn.id, cidr_block="10.0.0.0/24", display_name="hq-subnet",
            dns_label="hqsub")).data
        oci.wait_until(vn, vn.get_subnet(sub.id), "lifecycle_state", "AVAILABLE")
    log("network ready: ports 22/80/443 open, subnet", sub.id[-8:])
    return sub


def image():
    imgs = call(cp.list_images, T, operating_system="Canonical Ubuntu", operating_system_version="24.04",
                shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC").data
    log("image", imgs[0].display_name)
    return imgs[0].id


def existing():
    for i in call(cp.list_instances, T, display_name=NAME).data:
        if i.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return i
    return None


def public_ip(inst):
    att = call(cp.list_vnic_attachments, T, instance_id=inst.id).data
    return call(vn.get_vnic, att[0].vnic_id).data.public_ip


def main():
    sub = network()
    img = image()
    ads = [a.name for a in call(idn.list_availability_domains, T).data]
    inst = existing()
    n = 0
    while not inst and n < ROUNDS:
        n += 1
        for ad in ads:
            for ocpu, mem in SIZES:
                if inst:
                    break
                try:
                    inst = cp.launch_instance(oci.core.models.LaunchInstanceDetails(
                        compartment_id=T, availability_domain=ad, shape=SHAPE, display_name=NAME,
                        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=ocpu, memory_in_gbs=mem),
                        source_details=oci.core.models.InstanceSourceViaImageDetails(
                            image_id=img, boot_volume_size_in_gbs=BOOT_GB),
                        create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=sub.id, assign_public_ip=True),
                        metadata={"ssh_authorized_keys": PUBKEY})).data
                    log("LAUNCHED", ad, ocpu, "cores", mem, "GB")
                except oci.exceptions.ServiceError as e:
                    log("round", n, ad.split(":")[-1], f"{ocpu}c/{mem}G:", e.status, e.message)
                    time.sleep(90 if e.status == 429 else 30)
                except Exception as e:  # network hiccup: keep going
                    log("round", n, "error", type(e).__name__, e)
                    time.sleep(60)
            if inst:
                break
        if not inst:
            time.sleep(60)
    if not inst:
        sys.exit("no server after %d rounds" % n)
    inst = oci.wait_until(cp, cp.get_instance(inst.id), "lifecycle_state", "RUNNING", max_wait_seconds=1800).data
    ip = public_ip(inst)
    open("server_ip", "w").write(ip + "\n")
    log("RUNNING", inst.shape, inst.shape_config.ocpus, "OCPU", inst.shape_config.memory_in_gbs, "GB")
    print("HQ_SERVER_IP=" + ip, flush=True)


if __name__ == "__main__":
    main()
