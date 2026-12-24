FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends systemd systemd-sysv dbus tpm2-tools swtpm libtss2-tcti-swtpm0t64 python3 sudo curl util-linux procps expect iproute2 >/dev/null
COPY tpm-shim /usr/local/bin/tpm-shim
COPY swtpm.service /etc/systemd/system/swtpm.service
RUN chmod 755 /usr/local/bin/tpm-shim && for t in createprimary create load unseal getcap; do ln -s tpm-shim /usr/local/bin/tpm2_$t; done \
 && systemctl enable swtpm.service && useradd -m -s /bin/bash user && useradd -m -s /bin/bash other && echo 'user ALL=(ALL) NOPASSWD:ALL' >/etc/sudoers.d/user \
 && (getent group tss || groupadd -r tss) && usermod -aG tss user
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
