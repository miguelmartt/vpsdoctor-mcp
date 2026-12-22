# A disposable server for the tests: systemd, sshd, sudo, nginx and fail2ban, as in a small VPS.
ARG BASE=debian:13-slim
FROM ${BASE}
ARG SUDO=sudo
ENV DEBIAN_FRONTEND=noninteractive
RUN if command -v apt-get; then \
      echo 'Acquire::Retries "3";' > /etc/apt/apt.conf.d/80-retries \
      && apt-get update -q \
      && apt-get install -y -q --no-install-recommends systemd systemd-sysv dbus openssh-server "$SUDO" \
           fail2ban python3-systemd iptables nftables ufw nginx-light openssl iproute2 procps cron at ca-certificates \
      && systemctl enable nginx fail2ban; \
    else \
      dnf install -y -q epel-release \
      && dnf install -y -q systemd openssh-server "$SUDO" fail2ban-server firewalld nginx openssl iproute procps-ng cronie at \
      && systemctl disable firewalld && systemctl enable sshd nginx fail2ban; \
    fi
# fail2ban reads the journal, which is the only place where sshd logs here, and never bans the
# private addresses, which is where the tests come from.
RUN ssh-keygen -A \
    && printf '[sshd]\nenabled = true\nbackend = systemd\nignoreip = 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16\n' \
         > /etc/fail2ban/jail.d/tests.local \
    && systemctl mask getty.target console-getty.service systemd-logind.service \
         systemd-udevd.service systemd-udev-trigger.service systemd-modules-load.service
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
