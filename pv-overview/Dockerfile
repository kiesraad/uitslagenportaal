FROM node:24-slim AS builder
WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY . .
RUN npm run build

FROM nginx:alpine
RUN apk add --no-cache apache2-utils
# The image fills in the environment variables of a template on start.
COPY nginx/default.conf.template /etc/nginx/templates/
COPY --chmod=755 nginx/40-create-login.sh /docker-entrypoint.d/
COPY --from=builder /app/dist /usr/share/nginx/html
# Makes the image's start scripts set NGINX_LOCAL_RESOLVERS from /etc/resolv.conf.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
