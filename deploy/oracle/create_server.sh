#!/bin/bash
# Factory HQ: Always Free network + ARM server (4 OCPU / 24 GB / 200 GB) in the home region.
# Oracle Cloud Shell: bash create_server.sh   |   Mac: OCI_TENANCY=<ocid> HQ_TMP=<dir> PATH=~/.oci-venv/bin:$PATH bash create_server.sh
set -u
W="${HQ_TMP:-$HOME}"; C="$OCI_TENANCY"; L=$W/hq_create.log; exec > >(tee -a $L) 2>&1
echo 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPPSdwHF4IJpGJa4uq0o3Nd2BW9keSLD4xG02gKvpvzX factory-hq-oracle' > $W/hq_key.pub
V=$(oci network vcn list -c $C --display-name hq-vcn --query 'data[0].id' --raw-output 2>/dev/null)
if [ -z "$V" ] || [ "$V" = "null" ]; then
  V=$(oci network vcn create -c $C --cidr-blocks '["10.0.0.0/16"]' --display-name hq-vcn --dns-label hqvcn --wait-for-state AVAILABLE --query data.id --raw-output)
fi
echo "VCN $V"
G=$(oci network internet-gateway list -c $C --vcn-id $V --query 'data[0].id' --raw-output 2>/dev/null)
if [ -z "$G" ] || [ "$G" = "null" ]; then
  G=$(oci network internet-gateway create -c $C --vcn-id $V --is-enabled true --display-name hq-igw --wait-for-state AVAILABLE --query data.id --raw-output)
fi
echo "IGW $G"
RT=$(oci network vcn get --vcn-id $V --query 'data."default-route-table-id"' --raw-output)
SL=$(oci network vcn get --vcn-id $V --query 'data."default-security-list-id"' --raw-output)
oci network route-table update --rt-id $RT --force --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$G\"}]" >/dev/null && echo "ROUTE ok"
oci network security-list update --security-list-id $SL --force \
  --egress-security-rules '[{"destination":"0.0.0.0/0","protocol":"all","isStateless":false}]' \
  --ingress-security-rules '[{"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":22,"max":22}}},{"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":80,"max":80}}},{"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":443,"max":443}}},{"source":"0.0.0.0/0","protocol":"1","isStateless":false,"icmpOptions":{"type":3,"code":4}}]' >/dev/null && echo "PORTS 22/80/443 ok"
S=$(oci network subnet list -c $C --vcn-id $V --query 'data[0].id' --raw-output 2>/dev/null)
if [ -z "$S" ] || [ "$S" = "null" ]; then
  S=$(oci network subnet create -c $C --vcn-id $V --cidr-block 10.0.0.0/24 --display-name hq-subnet --dns-label hqsub --wait-for-state AVAILABLE --query data.id --raw-output)
fi
echo "SUBNET $S"
IMG=$(oci compute image list -c $C --operating-system "Canonical Ubuntu" --operating-system-version "24.04" --shape VM.Standard.A1.Flex --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)
echo "IMAGE $IMG"
I=$(oci compute instance list -c $C --display-name factory-hq --lifecycle-state RUNNING --query 'data[0].id' --raw-output 2>/dev/null)
for try in $(seq 1 ${HQ_TRIES:-100}); do
  [ -n "$I" ] && [ "$I" != "null" ] && break
  for AD in $(oci iam availability-domain list -c $C --query 'data[].name' --raw-output | tr -d '[]",'); do
   for SZ in 4:24 2:12; do
    [ -n "$I" ] && break
    echo "try $try $AD ${SZ%:*} cores ${SZ#*:} GB  $(date +%H:%M)"
    I=$(oci compute instance launch --no-retry -c $C --availability-domain $AD --shape VM.Standard.A1.Flex \
      --shape-config "{\"ocpus\":${SZ%:*},\"memoryInGBs\":${SZ#*:}}" --image-id $IMG --subnet-id $S --assign-public-ip true \
      --display-name factory-hq --ssh-authorized-keys-file $W/hq_key.pub --boot-volume-size-in-gbs 200 \
      --wait-for-state RUNNING --query data.id --raw-output 2>$W/launch.err)
    if [ -n "$I" ] && [ "$I" != "null" ]; then break; fi
    grep -o '"message": "[^"]*"' $W/launch.err | head -1; I=""; sleep 40
   done
   [ -n "$I" ] && break
  done
  [ -n "$I" ] && break
  sleep 120
done
IP=$(oci compute instance list-vnics --instance-id $I --query 'data[0]."public-ip"' --raw-output)
echo "HQ_SERVER_IP=$IP"
