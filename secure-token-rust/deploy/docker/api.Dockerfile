FROM rust:1.100-bookworm AS build
WORKDIR /src
COPY . .
RUN cargo build --locked --release -p st-api -p st-cli

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/target/release/st-api /usr/local/bin/st-api
COPY --from=build /src/target/release/st-cli /usr/local/bin/st-cli
USER 65532:65532
ENV ST_BIND=0.0.0.0:8080
EXPOSE 8080
ENTRYPOINT ["st-api"]
