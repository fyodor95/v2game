#pragma once

#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace cw {
inline std::string read(const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in) throw std::runtime_error("Не удалось открыть " + path.string());
    std::string result(static_cast<std::size_t>(in.tellg()), '\0');
    in.seekg(0);
    if (!in.read(result.data(), static_cast<std::streamsize>(result.size()))) {
        throw std::runtime_error("Не удалось прочитать " + path.string());
    }
    return result;
}

struct Entry {
    std::string_view key;
    std::string_view value;
    std::vector<Entry> children;
    bool block = false;

    const Entry* find(std::string_view name) const {
        for (const auto& entry : children) {
            if (entry.key == name) return &entry;
        }
        return nullptr;
    }

    const Entry& at(std::string_view name) const {
        if (const auto* entry = find(name)) return *entry;
        throw std::runtime_error("Отсутствует поле " + std::string(name));
    }

    std::string_view get(std::string_view name, std::string_view fallback = {}) const {
        if (const auto* entry = find(name)) return entry->value;
        return fallback;
    }
};

class Parser {
public:
    explicit Parser(std::string_view source) : source_(source) { advance(); }

    template<class Receive>
    void read_root(Receive receive, bool save = false) {
        while (!token_.empty() && token_ != "}") receive(entry());
        if (save && token_ == "}") advance();
        if (!token_.empty()) fail("лишняя закрывающая скобка");
    }

    Entry tree() {
        Entry root;
        read_root([&](Entry child) { root.children.push_back(std::move(child)); });
        return root;
    }

private:
    std::string_view source_;
    std::string_view token_;
    std::size_t offset_ = 0;

    static bool space(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

    void advance() {
        while (offset_ < source_.size()) {
            if (space(source_[offset_])) {
                ++offset_;
            } else if (source_[offset_] == '#') {
                while (offset_ < source_.size() && source_[offset_] != '\n') ++offset_;
            } else {
                break;
            }
        }
        const auto start = offset_;
        if (offset_ == source_.size()) {
            token_ = {};
            return;
        }
        const char first = source_[offset_++];
        if (first == '"') {
            while (offset_ < source_.size()) {
                const char current = source_[offset_++];
                if (current == '"') {
                    token_ = source_.substr(start, offset_ - start);
                    return;
                }
                if (current == '\\' && offset_ < source_.size()) ++offset_;
            }
            fail("незакрытая кавычка");
        }
        if (first != '=' && first != '{' && first != '}') {
            while (offset_ < source_.size()) {
                const char current = source_[offset_];
                if (space(current) || current == '=' || current == '{' || current == '}' ||
                    current == '"' || current == '#') break;
                ++offset_;
            }
        }
        token_ = source_.substr(start, offset_ - start);
    }

    static std::string_view unquote(std::string_view value) {
        if (!value.empty() && value.front() == '"') return value.substr(1, value.size() - 2);
        return value;
    }

    Entry entry() {
        Entry result;
        if (token_ != "{") {
            if (token_ == "=" || token_ == "}" || token_.empty()) fail("ожидалось значение");
            const auto first = unquote(token_);
            advance();
            if (token_ != "=") {
                result.value = first;
                return result;
            }
            result.key = first;
            advance();
        }
        if (token_ == "{") {
            result.block = true;
            advance();
            while (token_ != "}" && !token_.empty()) result.children.push_back(entry());
            if (token_.empty()) fail("незакрытый блок");
            advance();
        } else {
            if (token_.empty() || token_ == "}" || token_ == "=") fail("ожидалось значение");
            result.value = unquote(token_);
            advance();
        }
        return result;
    }

    [[noreturn]] void fail(const char* reason) const {
        throw std::runtime_error("Ошибка разбора на байте " + std::to_string(offset_) + " — " + reason);
    }
};
}
