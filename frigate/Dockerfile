# Frigate NVR — odam aniqlash va yuz tanish (Kamera boti uchun alohida Railway servisi)
FROM ghcr.io/blakeblackshear/frigate:stable

# Yuz modellari image ichida tayyor tursin. Aks holda ular birinchi ishga tushishda fonda
# yuklanadi va Frigate landmark detektorini fayl kelguncha yaratib qo'yib, yuz tanish
# qayta ishga tushmaguncha ishlamaydi (har yangi deployda shunday bo'lardi).
RUN mkdir -p /config/model_cache/facedet && cd /config/model_cache/facedet && \
    for f in facedet.onnx landmarkdet.yaml facenet.tflite; do \
      curl -fsSL -o "$f" "https://github.com/NickM-27/facenet-onnx/releases/download/v1.0/$f" || exit 1; \
    done && ls -la

# Konfiguratsiya repoda; baza, rasmlar, yozuvlar va yuz kutubxonasi /media/frigate volume'ida.
COPY config.template.yml /config/config.template.yml
COPY start.sh /kamera-start.sh
ENTRYPOINT ["/kamera-start.sh"]
