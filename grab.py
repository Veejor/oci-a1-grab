#!/usr/bin/env python3
"""Loop: try to launch an Always Free A1.Flex (2 OCPU / 12 GB) every INTERVAL seconds.
Prints nothing sensitive (public logs). Exit 0 + writes GRABBED file on success."""
import os, sys, time, random
import oci

INTERVAL = int(os.environ.get("INTERVAL", "60"))
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", str(5 * 3600 + 40 * 60)))
OCPUS, MEM = 2, 12
BOOT_GB = 50
NAME = "a1-free"

cfg = {
    "user": os.environ["OCI_USER"],
    "fingerprint": os.environ["OCI_FINGERPRINT"],
    "tenancy": os.environ["OCI_TENANCY"],
    "region": os.environ["OCI_REGION"],
    "key_content": os.environ["OCI_KEY"],
}
oci.config.validate_config(cfg)
T = cfg["tenancy"]
ident = oci.identity.IdentityClient(cfg)
comp = oci.core.ComputeClient(cfg)
vn = oci.core.VirtualNetworkClient(cfg)

def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)

def existing_a1():
    for i in oci.pagination.list_call_get_all_results(comp.list_instances, T).data:
        if i.shape == "VM.Standard.A1.Flex" and i.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return True
    return False

def get_subnet():
    subs = [s for s in vn.list_subnets(T).data if s.lifecycle_state == "AVAILABLE" and not s.prohibit_public_ip_on_vnic]
    if subs:
        return subs[0].id
    log("no public subnet, creating VCN")
    v = vn.create_vcn(oci.core.models.CreateVcnDetails(compartment_id=T, cidr_blocks=["10.0.0.0/16"], display_name="free-vcn", dns_label="freevcn")).data
    oci.wait_until(vn, vn.get_vcn(v.id), "lifecycle_state", "AVAILABLE")
    ig = vn.create_internet_gateway(oci.core.models.CreateInternetGatewayDetails(compartment_id=T, vcn_id=v.id, is_enabled=True, display_name="free-igw")).data
    oci.wait_until(vn, vn.get_internet_gateway(ig.id), "lifecycle_state", "AVAILABLE")
    vn.update_route_table(v.default_route_table_id, oci.core.models.UpdateRouteTableDetails(route_rules=[
        oci.core.models.RouteRule(destination="0.0.0.0/0", destination_type="CIDR_BLOCK", network_entity_id=ig.id)]))
    sl = vn.get_security_list(v.default_security_list_id).data
    ing = list(sl.ingress_security_rules) + [oci.core.models.IngressSecurityRule(protocol="all", source="0.0.0.0/0")]
    vn.update_security_list(sl.id, oci.core.models.UpdateSecurityListDetails(ingress_security_rules=ing))
    s = vn.create_subnet(oci.core.models.CreateSubnetDetails(compartment_id=T, vcn_id=v.id, cidr_block="10.0.0.0/24", display_name="free-subnet", dns_label="sub")).data
    oci.wait_until(vn, vn.get_subnet(s.id), "lifecycle_state", "AVAILABLE")
    return s.id

def get_image():
    imgs = comp.list_images(T, operating_system="Canonical Ubuntu", shape="VM.Standard.A1.Flex",
                            sort_by="TIMECREATED", sort_order="DESC").data
    for want in ("24.04", "22.04"):
        for im in imgs:
            if im.operating_system_version.startswith(want) and "Minimal" not in im.operating_system_version:
                return im.id
    return imgs[0].id

def main():
    if existing_a1():
        log("A1 instance already exists; nothing to do")
        open("GRABBED", "w").write("exists")
        return 0
    ads = [a.name for a in ident.list_availability_domains(T).data]
    subnet, image = get_subnet(), get_image()
    ssh = os.environ["VM_SSH_PUB"]
    start, n = time.time(), 0
    while time.time() - start < MAX_SECONDS:
        for ad in ads:
            n += 1
            try:
                comp.launch_instance(oci.core.models.LaunchInstanceDetails(
                    compartment_id=T, availability_domain=ad, display_name=NAME,
                    shape="VM.Standard.A1.Flex",
                    shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=OCPUS, memory_in_gbs=MEM),
                    source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=image, boot_volume_size_in_gbs=BOOT_GB),
                    create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=subnet, assign_public_ip=True),
                    metadata={"ssh_authorized_keys": ssh}))
                log(f"attempt {n}: SUCCESS")
                open("GRABBED", "w").write("ok")
                return 0
            except oci.exceptions.ServiceError as e:
                msg = (e.message or "")[:60]
                log(f"attempt {n}: {e.status} {e.code} {msg}")
                if e.status == 429:
                    time.sleep(30)
                elif e.status in (401, 404) and "capacity" not in msg.lower():
                    log("auth/config error, stopping")
                    return 2
            except Exception as e:
                log(f"attempt {n}: error {type(e).__name__}")
        time.sleep(INTERVAL + random.randint(0, 5))
    log("time budget used, exiting for next run")
    return 0

if __name__ == "__main__":
    sys.exit(main())
