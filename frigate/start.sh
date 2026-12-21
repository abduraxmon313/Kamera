#!/bin/sh
# Railway o'zgaruvchilaridan konfiguratsiya yasab, Frigate'ni ishga tushiradi.
W="${DETECT_WIDTH:-960}"; H="${DETECT_HEIGHT:-1080}"
# Railway ichki tarmog'i IPv6: bot Frigate API'siga [::]:5000 orqali ulanadi. IPv6 yo'q joyda nginx
# [::] ni ocholmay yiqiladi — shuning uchun faqat mavjud bo'lsa yoqamiz.
if [ -s /proc/net/if_inet6 ]; then V6=true; else V6=false; fi
# 1-kamera (yuqori linza) niqobi: harakat bu yerda hisobga olinmaydi
if [ "${IGNORE_TOP_LENS:-1}" = "1" ]; then MASK='"0,0,1,0,1,0.5,0,0.5"'; else MASK='""'; fi
sed -e "s/__DETECT_W__/$W/" -e "s/__DETECT_H__/$H/" -e "s/__IPV6__/$V6/" -e "s/__MOTION_MASK__/$MASK/" \
    /config/config.template.yml > /config/config.yml
echo "[kamera] aniqlash o'lchami: ${W}x${H}; IPv6: $V6; 1-kamera e'tiborsiz: ${IGNORE_TOP_LENS:-1}; kamera oqimi: ${FRIGATE_KAMERA_URL%%\?*}"
echo "[kamera] umumiy xotira (SHM): $(df -h /dev/shm | awk 'NR==2{print $2}')"
mkdir -p /media/frigate
exec /init "$@"
