FROM rust:1.100-bookworm AS build
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      amd64) arch=x86_64; digest=73a40ba6c7a1c4d2dc92f59976dfb043203e52d714d20efc906297a254a7a838 ;; \
      arm64) arch=aarch64; digest=0e36be83aaffe3e7d035547b5c7bd496c27c9b1d0956353ed47fcae39f9f3f08 ;; \
      *) exit 1 ;; esac && \
    mkdir /rtk && cd /rtk && \
    curl -fsSL "https://github.com/rtk-ai/rtk/releases/download/v1.4.0/rtk-oss-${arch}-unknown-linux-musl.tar.gz" -o archive && \
    echo "$digest  archive" | sha256sum -c - && tar -xzf archive rtk LICENSE
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY crates crates
COPY migrations migrations
COPY docs docs
COPY dashboard dashboard
RUN --mount=type=cache,target=/usr/local/cargo/registry --mount=type=cache,target=/src/target \
    cargo build --locked --release -j 2 -p st-api -p st-cli -p st-worker && \
    cp target/release/st-api target/release/st-cli target/release/st-worker /tmp/

FROM debian:bookworm-slim AS api
COPY --from=build /rtk/rtk /usr/local/bin/rtk-oss
COPY --from=build /rtk/LICENSE /usr/local/share/doc/rtk-oss/LICENSE
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /tmp/st-api /usr/local/bin/st-api
COPY --from=build /tmp/st-cli /usr/local/bin/st-cli
USER 65532:65532
ENV ST_BIND=0.0.0.0:8080
EXPOSE 8080
ENTRYPOINT ["st-api"]

FROM debian:bookworm-slim AS worker
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git && rm -rf /var/lib/apt/lists/*
COPY --from=build /tmp/st-worker /usr/local/bin/st-worker
USER 65532:65532
ENTRYPOINT ["st-worker"]
