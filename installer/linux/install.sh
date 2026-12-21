#!/bin/sh
# Puts Slidelogue in the applications menu, for you only, running it from this folder:
#
#     ./install.sh             add it (again after moving this folder)
#     ./install.sh --remove    take it out, and say whether to delete what it downloaded
#
# Nothing else is changed, and nothing needs root.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
data=${XDG_DATA_HOME:-$HOME/.local/share}
entry=$data/applications/slidelogue.desktop
icon=$data/icons/hicolor/256x256/apps/slidelogue.png

refresh() {
    # Most menus see the change by themselves; these make sure, where they exist.
    command -v update-desktop-database >/dev/null 2>&1 &&
        update-desktop-database "$data/applications" >/dev/null 2>&1 || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 &&
        gtk-update-icon-cache --quiet "$data/icons/hicolor" >/dev/null 2>&1 || true
}

case ${1:-} in
"")
    case $here in
    *[\"\`\$\\%]*)
        echo "This folder's path has one of \" \` \$ \\ % in it, which a menu entry cannot" >&2
        echo "hold. Move the folder elsewhere and run this again." >&2
        exit 1 ;;
    esac
    # Catch missing runtime libraries before creating a launcher. Removal
    # must still work on a machine where the engine cannot load.
    "$here/Slidelogue" --check
    mkdir -p "$(dirname "$entry")" "$(dirname "$icon")"
    cp "$here/_internal/slidelogue/slidelogue.png" "$icon"
    cat > "$entry" <<EOF
[Desktop Entry]
Type=Application
Name=Slidelogue
Comment=Turn lecture videos into their slides, each with what was said on it
Exec="$here/Slidelogue"
Icon=slidelogue
Terminal=false
Categories=Education;
StartupWMClass=Slidelogue
EOF
    refresh
    echo "Slidelogue is in the applications menu. Run this again if you move this folder."
    ;;
--remove)
    rm -f "$entry" "$icon"
    refresh
    echo "Slidelogue is out of the applications menu."
    printf "Also delete the downloaded speech models (several GB), saved sign-in cookies, logs and settings? [y/N] "
    read -r answer || answer=
    case $answer in
    [yY]*)
        report=$(mktemp)
        if "$here/Slidelogue" --delete-data "$report"; then
            echo "Deleted."
        else
            echo "Some of it could not be deleted. It is in:" >&2
            cat "$report" >&2
            echo >&2
        fi
        rm -f "$report" ;;
    esac
    echo "To remove the app itself, delete this folder, with any downloads still in it:"
    echo "$here"
    ;;
*)
    echo "Usage: $0 [--remove]" >&2
    exit 2 ;;
esac
