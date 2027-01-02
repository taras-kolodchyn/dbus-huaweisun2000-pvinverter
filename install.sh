#!/bin/bash
set -eu

SCRIPT_DIR=$(cd -- "$(dirname -- "$0")" >/dev/null 2>&1 && pwd)
SERVICE_NAME=$(basename "$SCRIPT_DIR")
RC_LOCAL="/data/rc.local"
GUI_V2_DIR="/opt/victronenergy/gui-v2"
BACKUP_DIR="$SCRIPT_DIR/.install-backup"
LEGACY_GUI_V2_BACKUP_DIR="$BACKUP_DIR/gui-v2"
RC_LOCAL_ENTRY="sh $SCRIPT_DIR/install.sh"
LEGACY_RC_LOCAL_ENTRY="$SCRIPT_DIR/install.sh"

if [ -f "$SCRIPT_DIR/.driver-update/pending" ]; then
    python3 -IB "$SCRIPT_DIR/.driver-update/recover.py" recover "$SCRIPT_DIR"
    exec sh "$SCRIPT_DIR/install.sh"
fi

restore_legacy_gui_v2_backups() {
    local backup_root=$1
    local target_root=$2
    local backup_path
    local relative_path
    local target_path

    if [ ! -d "$backup_root" ] || [ ! -d "$target_root" ]; then
        return
    fi

    echo "INFO: Restoring legacy gui-v2 overlay backups from $backup_root"
    find "$backup_root" -type f -name '*.orig' | while read -r backup_path; do
        relative_path=${backup_path#"$backup_root"/}
        target_path="$target_root/${relative_path%.orig}"

        mkdir -p "$(dirname "$target_path")"
        echo "INFO: Restoring $target_path from $backup_path"
        cp "$backup_path" "$target_path"
        rm -f "$backup_path"
    done

    find "$backup_root" -depth -type d -empty -delete 2>/dev/null || true
    rmdir "$BACKUP_DIR" 2>/dev/null || true
}

echo "SCRIPT_DIR: $SCRIPT_DIR"
echo "SERVICE_NAME: $SERVICE_NAME"
python3 -IB "$SCRIPT_DIR/service/manage.py" install "$SCRIPT_DIR"

if [ ! -f "$RC_LOCAL" ]; then
    touch "$RC_LOCAL"
    chmod 755 "$RC_LOCAL"
    echo "#!/bin/bash" >> "$RC_LOCAL"
    echo >> "$RC_LOCAL"
fi

sed -i "\~$LEGACY_RC_LOCAL_ENTRY~d" "$RC_LOCAL"
grep -qxF "$RC_LOCAL_ENTRY" "$RC_LOCAL" || echo "$RC_LOCAL_ENTRY" >> "$RC_LOCAL"

restore_legacy_gui_v2_backups "$LEGACY_GUI_V2_BACKUP_DIR" "$GUI_V2_DIR"
