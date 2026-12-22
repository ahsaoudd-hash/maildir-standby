# Lab image: both the source and the standby run it (tests/lab/lab.py)
ARG BASE=ubuntu:24.04
FROM ${BASE}
ENV DEBIAN_FRONTEND=noninteractive
RUN echo "postfix postfix/main_mailer_type select Local only" | debconf-set-selections \
 && apt-get update -q && apt-get install -yq --no-install-recommends openssh-server openssh-client rsync openssl procps \
    python3 python3-pip python3-setuptools python3-wheel dovecot-imapd dovecot-pop3d dovecot-lmtpd dovecot-mysql \
    postfix mariadb-server mariadb-client >/dev/null
COPY . /src
RUN pip install -q --break-system-packages --no-build-isolation /src && mkdir -p /run/sshd /root/.ssh /etc/maildir-standby \
 && install -m 755 /src/tests/lab/systemctl /usr/local/bin/systemctl
CMD ["/usr/sbin/sshd", "-D", "-e"]
