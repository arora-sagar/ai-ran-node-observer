# SPDX-License-Identifier: MIT
#
# Optional image for ran-node-observer. Not needed by default: the DaemonSets run the stock UBI
# image and mount exporter.py from a ConfigMap. Build this one for a registry that has to host
# everything (mirrored / disconnected clusters), see README.md "Optional: own image".
FROM registry.access.redhat.com/ubi9/ubi-minimal:latest
RUN microdnf install -y python3 && microdnf clean all
COPY exporter.py /opt/ran-node-observer/exporter.py
USER 65534
ENTRYPOINT ["python3", "-I", "-B", "/opt/ran-node-observer/exporter.py"]
