#!/bin/sh
# Railway o'zgaruvchilaridan konfiguratsiya yasab, Frigate'ni ishga tushiradi.
W="${DETECT_WIDTH:-960}"; H="${DETECT_HEIGHT:-1080}"
# Railway ichki tarmog'i IPv6: bot Frigate API'siga [::]:5000 orqali ulanadi. IPv6 yo'q joyda nginx
# [::] ni ocholmay yiqiladi — shuning uchun faqat mavjud bo'lsa yoqamiz.
if [ -s /proc/net/if_inet6 ]; then V6=true; else V6=false; fi
sed -e "s/__DETECT_W__/$W/" -e "s/__DETECT_H__/$H/" -e "s/__IPV6__/$V6/" /config/config.template.yml > /config/config.yml
echo "[kamera] aniqlash o'lchami: ${W}x${H}; IPv6: $V6; kamera oqimi: ${FRIGATE_KAMERA_URL%%\?*}"
echo "[kamera] umumiy xotira (SHM): $(df -h /dev/shm | awk 'NR==2{print $2}')"
mkdir -p /media/frigate
exec /init "$@"
