FROM rust:1.100-bookworm AS build
WORKDIR /src
COPY . .
RUN cargo build --locked --release -p st-worker

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/target/release/st-worker /usr/local/bin/st-worker
USER 65532:65532
ENTRYPOINT ["st-worker"]
