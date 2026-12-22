#!/bin/bash
# Sets up the server side of vpsdoctor-mcp. Run it on the server, as root:
#
#   sudo ./install.sh --public-key-file vpsdoctor-mcp-key.pub
#
# It leaves:
#   1. A system user only for this (vpsdoctor-mcp).
#   2. The scripts of this folder in /opt/vpsdoctor-mcp.
#   3. A sudo rule: that user can run those scripts as root, and nothing else.
#   4. Its SSH key, tied to gate.sh: whatever the key asks for, only those scripts run.
#
# Options:
#   --public-key-file FILE   let in the key of your computer (the .pub file ssh-keygen creates)
#   --public-key "KEY"       the same, giving the text of the key
#   (none of them)           keep the keys there are, or create one here the first time
#
# Run it again to update. It keeps the keys, allowed_services.conf and config.sh. The environment
# variables SCRIPTS_DIR and SVC_USER change the folder and the user.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
umask 022

die() {
  echo "install.sh: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

SCRIPTS_DIR="${SCRIPTS_DIR:-/opt/vpsdoctor-mcp}"
SVC_USER="${SVC_USER:-vpsdoctor-mcp}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

new_key=""
while (($#)); do
  case $1 in
    --public-key) new_key=${2:?"--public-key needs the text of the key"} && shift 2 ;;
    --public-key-file)
      [[ -r ${2:-} ]] || die "can't read the public key: ${2:-no file given}"
      new_key=$(<"$2") && shift 2
      ;;
    -h | --help)
      sed -n '2,/^set /{s/^# \{0,1\}//;/^set /!p}' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

# --- checks, before touching anything ---

((EUID == 0)) || die "run it as root (sudo ./install.sh)"
for program in sudo visudo ssh-keygen systemctl runuser; do
  command -v "$program" >/dev/null || die "$program is missing on this server, and this needs it"
done
[[ -f $SOURCE_DIR/gate.sh && -f $SOURCE_DIR/lib/common.sh ]] || die "copy the whole scripts folder, not just install.sh"

# Both end up in sudoers and in authorized_keys: plain names only.
[[ $SVC_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "SVC_USER is not a valid user name: $SVC_USER"
[[ $SCRIPTS_DIR =~ ^(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+$ ]] || die "SCRIPTS_DIR must be an absolute path of plain characters: $SCRIPTS_DIR"
[[ $SOURCE_DIR != "$SCRIPTS_DIR" ]] || die "run it from the folder you copied, not from $SCRIPTS_DIR"
[[ $(id -u "$SVC_USER" 2>/dev/null) != 0 ]] || die "$SVC_USER is root: this needs a user without privileges"

# Whoever can write in one of these folders decides what the scripts are, and they run as root.
folder=$SCRIPTS_DIR
while [[ $folder != / ]]; do
  folder=$(dirname "$folder")
  [[ -d $folder ]] || continue
  read -r owner mode < <(stat -c '%u %a' "$folder")
  if [[ $owner != 0 ]] || (((8#$mode & 8#022) != 0)); then
    die "$folder must belong to root and not be writable by others, because the scripts in $SCRIPTS_DIR run as root"
  fi
done

# And the same goes for the folder the scripts come from.
open=$(find -H "$SOURCE_DIR" -maxdepth 2 ! -type l -perm -002 -print -quit)
[[ -z $open ]] || die "anybody on this server can write in $open, and what is in there will run as root. Look at it, and then: chmod -R o-w $SOURCE_DIR"
scripts=()
for file in "$SOURCE_DIR"/*.sh; do
  name=$(basename "$file")
  case $name in install.sh | gate.sh | config.sh) continue ;; esac
  [[ $name =~ ^[a-z0-9_]+\.sh$ ]] || die "$name: only lowercase letters, numbers and _ in the name of a script"
  scripts+=("$name")
done

new_key=${new_key//$'\r'/}
if [[ -n $new_key ]]; then
  [[ $new_key != *"PRIVATE KEY"* ]] || die "that is the private key, which must not leave your computer. Give the .pub file"
  if [[ ! $new_key =~ ^(ssh|ecdsa|sk)-[A-Za-z0-9@.-]+\ [A-Za-z0-9+/=]+(\ [^$'\n']*)?$ ]] || ! ssh-keygen -l -f - <<<"$new_key" >/dev/null 2>&1; then
    die "that is not a public SSH key. It is one line, like: ssh-ed25519 AAAA… you@laptop"
  fi
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# --- user ---

if id "$SVC_USER" >/dev/null 2>&1; then
  step "The user $SVC_USER already exists"
else
  step "Creating the user $SVC_USER"
  useradd --system --create-home --comment vpsdoctor-mcp "$SVC_USER"
fi
IFS=: read -r _ _ _ _ comment home shell < <(getent passwd "$SVC_USER")
[[ -n $home && $home != / ]] || die "the user $SVC_USER has no home directory, and its SSH key goes there"
ssh_dir=$home/.ssh
set_aside=()
if [[ ($SVC_USER == vpsdoctor-mcp || $comment == vpsdoctor-mcp) && $home == */"$SVC_USER" ]]; then
  # An account only for this. sshd starts gate.sh with the shell of the user: bash would read
  # ~/.bashrc before, and sh reads nothing. "*" is a password that nothing matches.
  dedicated=true
  usermod --shell /bin/sh --password '*' "$SVC_USER"
  # Its home belongs to root and only has the keys, so nothing in it changes but with this installer.
  # Up to 0.2.1 the key could run commands as this user, and leave there something to come back, like
  # a second file of keys or variables that sshd loads.
  [[ ! -L $home ]] || die "$home is a symbolic link, and it has to be a folder"
  mkdir -p "$home"
  chown root:root "$home" && chmod 755 "$home"
  put_aside() {
    [[ -n ${aside:-} ]] || aside=$(mktemp -d "$home/set-aside-XXXXXX")
    local name=${1##*/}
    while [[ -e $aside/$name || -L $aside/$name ]]; do name+=.2; done
    mv "$1" "$aside/$name"
    set_aside+=("$name")
  }
  # Its programs first: one of them could put a scheduled job back as soon as it is taken away. With
  # -U too, because crontab and at turn into root, and only the real user says who started them.
  stop_everything() {
    for _ in {1..20}; do
      pkill -KILL -u "$SVC_USER" 2>/dev/null || pkill -KILL -U "$SVC_USER" 2>/dev/null || break
      sleep 0.1
    done
    if crontab -l -u "$SVC_USER" >"$work/crontab" 2>/dev/null; then
      put_aside "$work/crontab"
      crontab -r -u "$SVC_USER"
    fi
    for job in $(atq 2>/dev/null | awk -v user="$SVC_USER" '$NF == user {print $1}'); do
      at -c "$job" >"$work/at-job-$job" && put_aside "$work/at-job-$job"
      atrm "$job" || true
    done
    loginctl disable-linger "$SVC_USER" 2>/dev/null || rm -f "/var/lib/systemd/linger/$SVC_USER"
  }
  stop_everything
  chown -hR root:root "$home"
  shopt -s nullglob dotglob
  for file in "$home"/*; do
    name=${file##*/}
    if [[ $name == set-aside-* || ($name == .ssh && -d $file && ! -L $file) ]]; then continue; fi
    # Two things that nobody has put there: Ubuntu's .cache, and the copy of /etc/skel of a new user.
    if [[ $name == .cache || (-f $file && ! -L $file && -f /etc/skel/$name && $(sha256sum <"$file") == "$(sha256sum <"/etc/skel/$name")") ]]; then
      rm -rf "$file"
    else
      put_aside "$file"
    fi
  done
  install -d -m 755 "$ssh_dir"
  for file in "$ssh_dir"/*; do
    if [[ -f $file && ! -L $file && ${file##*/} =~ ^(authorized_keys|id_ed25519(\.pub)?)$ ]]; then
      chmod go-w "$file"
    else
      put_aside "$file"
    fi
  done
  shopt -u nullglob dotglob
else
  dedicated=false
  echo "    It was already on this server, so its files stay as they are. An account only for this is safer"
  # sshd needs a shell to start gate.sh with. Any will do.
  if [[ $shell == */nologin || $shell == */false ]]; then usermod --shell /bin/sh "$SVC_USER"; fi
fi
# In the files of somebody else's account, root would follow any link: let that user do it.
in_home() { if $dedicated; then "$@"; else runuser -u "$SVC_USER" -- "$@"; fi; }

# --- scripts ---

step "Installing the scripts in $SCRIPTS_DIR"
install -d -o root -g root -m 755 "$SCRIPTS_DIR" "$SCRIPTS_DIR/lib"
for name in gate.sh "${scripts[@]}"; do
  install -o root -g root -m 755 "$SOURCE_DIR/$name" "$SCRIPTS_DIR/$name"
done
install -o root -g root -m 644 "$SOURCE_DIR/lib/common.sh" "$SCRIPTS_DIR/lib/common.sh"
install -o root -g root -m 644 "$SOURCE_DIR/VERSION" "$SOURCE_DIR/config.sh.example" "$SCRIPTS_DIR/"

# allowed_services.conf comes with an example, so the one already on the server wins. config.sh
# doesn't come with this folder: if it is here, somebody put it here to be installed.
if [[ -f $SCRIPTS_DIR/allowed_services.conf ]]; then
  echo "    allowed_services.conf stays as it is"
else
  install -o root -g root -m 644 "$SOURCE_DIR/allowed_services.conf" "$SCRIPTS_DIR/allowed_services.conf"
fi
[[ ! -f $SOURCE_DIR/config.sh ]] || install -o root -g root -m 600 "$SOURCE_DIR/config.sh" "$SCRIPTS_DIR/config.sh"
[[ ! -f $SCRIPTS_DIR/config.sh ]] || { chown root:root "$SCRIPTS_DIR/config.sh" && chmod go-w "$SCRIPTS_DIR/config.sh"; }

# Up to 0.2.1 the installer copied itself there, and the sudo rule covered any script in the folder.
if [[ -f $SCRIPTS_DIR/install.sh ]] && grep -q "vpsdoctor-mcp" "$SCRIPTS_DIR/install.sh"; then rm -f "$SCRIPTS_DIR/install.sh"; fi
for file in "$SCRIPTS_DIR"/*.sh; do
  name=$(basename "$file")
  [[ " gate.sh config.sh ${scripts[*]} " == *" $name "* ]] ||
    echo "    WARNING: $file is not in this version, so it can't run as root any more. If it is yours, copy it to $SOURCE_DIR and run install.sh again"
done

# --- sudo ---

step "Letting $SVC_USER run these as root (/etc/sudoers.d/vpsdoctor-mcp)"
echo "    ${scripts[*]}"
{
  echo "# Written by install.sh of vpsdoctor-mcp, which replaces it every time it runs."
  echo "# $SVC_USER can run these scripts as root without a password, and nothing else."
  printf "$SVC_USER ALL=(root) NOPASSWD: $SCRIPTS_DIR/%s\n" "${scripts[@]}"
} >"$work/sudoers"
# Checked before it goes in: a broken file in sudoers.d can leave the server without sudo.
visudo -cf "$work/sudoers" >/dev/null || die "visudo rejects the sudo rule. Nothing has changed in sudoers"
install -o root -g root -m 440 "$work/sudoers" /etc/sudoers.d/vpsdoctor-mcp

# --- SSH key ---

if $dedicated; then
  key=$ssh_dir/id_ed25519 mode=644
else
  key=$ssh_dir/vpsdoctor-mcp mode=600 # id_ed25519 may be the one that person uses
  in_home mkdir -p -m 700 "$ssh_dir"
fi

# "restrict" turns off terminals and forwarding of any kind, and "command" makes sshd run gate.sh
# whatever the client asks for. The other prefix is the one 0.2.1 wrote, without a command: a key
# with it could run anything as this user. In an account only for this, every key gets the new one.
options="restrict,command=\"$SCRIPTS_DIR/gate.sh\""
old_options="no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding"
public_key='(ssh|ecdsa|sk)-[A-Za-z0-9@.-]+ [A-Za-z0-9+/=]+'
managed=0 others=0
: >"$work/authorized_keys"
if in_home test -f "$ssh_dir/authorized_keys"; then
  while IFS= read -r line || [[ -n $line ]]; do
    other=0
    if [[ $line == "$old_options "* ]]; then
      line="$options ${line#"$old_options "}"
    elif [[ $line =~ ^restrict,command=\"[^\"]*/gate\.sh\"\ (.*)$ ]]; then
      line="$options ${BASH_REMATCH[1]}"
    elif [[ $line =~ [^[:space:]] && $line != \#* ]]; then
      other=1
      # With options of its own there is no telling what it could do, so it is left as a comment.
      if $dedicated; then
        if [[ $line =~ ^$public_key ]]; then line="$options $line"; else line="# $line"; fi
      fi
    fi
    if [[ $line == "$options "* ]]; then
      # The new key may already be there: it goes in below, only once.
      [[ -n $new_key && $line == *" $(cut -d' ' -f2 <<<"$new_key")"* ]] && continue
      managed=$((managed + 1))
    fi
    others=$((others + other))
    printf '%s\n' "$line" >>"$work/authorized_keys"
  done < <(in_home cat "$ssh_dir/authorized_keys")
fi
created=false
if [[ -n $new_key ]]; then
  step "Adding your SSH key"
  printf '%s\n' "$options $new_key" >>"$work/authorized_keys"
elif ((managed)); then
  step "Keeping the SSH keys it already has: $managed"
else
  if ! in_home test -f "$key.pub"; then
    step "Creating an SSH key"
    in_home ssh-keygen -q -t ed25519 -N "" -C "$SVC_USER@$(uname -n)" -f "$key"
  fi
  created=true
  printf '%s\n' "$options $(in_home cat "$key.pub")" >>"$work/authorized_keys"
fi
in_home tee "$ssh_dir/authorized_keys.new" <"$work/authorized_keys" >/dev/null
in_home chmod "$mode" "$ssh_dir/authorized_keys.new"
in_home mv -f "$ssh_dir/authorized_keys.new" "$ssh_dir/authorized_keys"
if $dedicated; then stop_everything; fi # until now, the key of 0.2.1 could still come in and run something
if command -v restorecon >/dev/null; then restorecon -R "$ssh_dir" "$SCRIPTS_DIR" 2>/dev/null || true; fi

# --- does it work? ---

# The same path as a connection: gate.sh, as the user and without a terminal, and then sudo.
ask() { SSH_ORIGINAL_COMMAND=$1 setsid -w runuser -u "$SVC_USER" -- "$SCRIPTS_DIR/gate.sh" </dev/null; }
step "Checking that $SVC_USER can run the scripts, and nothing else"
ask "sudo -n $SCRIPTS_DIR/snapshot.sh" >"$work/out" 2>"$work/err" ||
  die "the self-test failed: $(cat "$work/err")"
if ask "id" >/dev/null 2>&1; then die "the self-test failed: gate.sh let through a command that is not one of the scripts"; fi

# sshd can restrict who logs in. Then everything here works and no connection ever does.
config=$(sshd -T -C "user=$SVC_USER,host=localhost,addr=127.0.0.1" 2>/dev/null || true)
matches() { # matches <setting> <names…>: is one of the names in that list of patterns?
  local pattern name
  while read -r _ pattern; do
    # shellcheck disable=SC2053 # they are patterns: "deploy-*", "admin@10.0.0.*"
    for name in "${@:2}"; do [[ $name == ${pattern%%@*} ]] && return 0; done
  done < <(grep "^$1 " <<<"$config")
  return 1
}
read -ra groups < <(id -nG "$SVC_USER")
blocked=""
if grep -q '^allowusers ' <<<"$config" && ! matches allowusers "$SVC_USER"; then blocked=AllowUsers; fi
if grep -q '^allowgroups ' <<<"$config" && ! matches allowgroups "${groups[@]}"; then blocked=AllowGroups; fi
if matches denyusers "$SVC_USER"; then blocked=DenyUsers; fi
if matches denygroups "${groups[@]}"; then blocked=DenyGroups; fi
if grep -q '^pubkeyauthentication no' <<<"$config"; then blocked=PubkeyAuthentication; fi
# The files where it looks for keys can have %h and %u in them, or start from the home folder.
files=$(sed -n 's/^authorizedkeysfile / /p' <<<"$config")
files=${files//%h/$home} files=${files//%u/$SVC_USER}
[[ -z $files || " $files " == *" $ssh_dir/authorized_keys "* || " $files " == *" .ssh/authorized_keys "* ]] || blocked=AuthorizedKeysFile

echo
echo "Installed: vpsdoctor-mcp $(<"$SCRIPTS_DIR/VERSION") on $(uname -n)."
if [[ -n $blocked ]]; then
  echo
  echo "WARNING: sshd will not let $SVC_USER in, because of $blocked in its configuration:"
  grep -rnE "^\s*$blocked\s" /etc/ssh/sshd_config /etc/ssh/sshd_config.d 2>/dev/null | sed 's/^/  /' || true
  echo "Change that line, check it with 'sshd -t' and apply it with 'systemctl reload sshd' (ssh on Debian and Ubuntu)."
fi
if ((others)); then
  echo
  if $dedicated; then
    echo "WARNING: $ssh_dir/authorized_keys had $others key(s) that install.sh had not put there."
    echo "Now they can only run the scripts too, or are commented out if they had options of their own."
    echo "If you don't know whose they are, delete them from that file."
  else
    echo "WARNING: $ssh_dir/authorized_keys has $others more key(s), without the limits of this one."
  fi
fi
if ((${#set_aside[@]})); then
  echo
  # %q, because whoever chose the names could hide this with the codes that move the cursor.
  echo "WARNING: $SVC_USER had these, and install.sh had not put them there:$(printf ' %q' "${set_aside[@]}")"
  echo "They are in $aside now, where they do nothing. If you don't know where they come"
  echo "from, somebody else has used the key: read them, delete it from $ssh_dir/authorized_keys"
  echo "and run install.sh again with a new one."
fi

echo
echo "On this server, write the services you want to look after in:"
echo "  $SCRIPTS_DIR/allowed_services.conf"
echo
echo "On the computer where your AI client runs:"
if $created && [[ -f $key ]]; then
  echo "  - Copy there the private key, and then delete it from here: $key"
fi
echo "  - Settings: VPS_HOST=<this server>  VPS_USER=$SVC_USER  VPS_SSH_KEY_PATH=<the private key>$([[ $SCRIPTS_DIR == /opt/vpsdoctor-mcp ]] || echo "  SCRIPTS_DIR=$SCRIPTS_DIR")"
echo "  - Try it with: vpsdoctor-mcp check"
echo "    The first time it shows the fingerprint of this server. It must be one of these:"
for file in /etc/ssh/ssh_host_*_key.pub; do
  [[ ! -f $file ]] || ssh-keygen -l -f "$file" | awk '{print "      " $2 " " $NF}'
done
