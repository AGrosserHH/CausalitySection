# syntax=docker/dockerfile:1
# Build context: the aitiolin/ folder (see compose.yaml).
FROM node:22-alpine AS build
WORKDIR /src
COPY causal-frontend/package.json causal-frontend/package-lock.json ./
RUN npm ci
COPY causal-frontend ./
RUN npm run build

FROM nginx:1.28-alpine
COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 80
