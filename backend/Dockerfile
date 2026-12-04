FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PICO_SDK_PATH=/opt/pico-sdk \
    STM32_CMSIS_PATH=/opt/stm32-cmsis \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc-arm-none-eabi \
        libnewlib-arm-none-eabi \
        libstdc++-arm-none-eabi-newlib \
        cmake \
        build-essential \
        git \
        curl \
        ca-certificates \
        python3-dev \
        pkg-config \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @wokwi/cli

RUN if [ ! -d "$PICO_SDK_PATH/.git" ]; then \
        git clone --depth 1 --branch 2.1.0 https://github.com/raspberrypi/pico-sdk.git "$PICO_SDK_PATH" \
        && cd "$PICO_SDK_PATH" \
        && git submodule update --init --depth 1; \
    fi

RUN git clone --depth 1 https://github.com/STMicroelectronics/cmsis_device_f1.git "$STM32_CMSIS_PATH/cmsis_device_f1" \
    && git clone --depth 1 --filter=blob:none --sparse https://github.com/ARM-software/CMSIS_5.git "$STM32_CMSIS_PATH/CMSIS_5" \
    && git -C "$STM32_CMSIS_PATH/CMSIS_5" sparse-checkout set CMSIS/Core/Include

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Bake the ChromaDB RAG index (SVD registers + vendor docs) into the image.
RUN python -m app.knowledge.rag

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
