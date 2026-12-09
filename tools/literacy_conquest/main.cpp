#include "clausewitz.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <iomanip>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#else
#include <iconv.h>
#endif
#include <iostream>
#include <map>
#include <queue>
#include <set>
#include <tuple>

namespace fs = std::filesystem;
using cw::Entry;
using std::string;
using std::string_view;
using Number = std::int64_t;

constexpr int q15 = 32768;
// Движок суммирует вклады отдельно для каждого типа POP.
constexpr std::size_t max_pop_types = 32;

Number integer(string_view value) {
    Number result;
    const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), result);
    if (error != std::errc{} || end != value.data() + value.size()) {
        throw std::runtime_error("Ожидалось целое число — " + string(value));
    }
    return result;
}

double decimal(string_view value) {
    double result;
    const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), result);
    if (error != std::errc{} || end != value.data() + value.size() || !std::isfinite(result)) {
        throw std::runtime_error("Ожидалось десятичное число — " + string(value));
    }
    return result;
}

int thousandths(string_view value) { return static_cast<int>(std::lround(1000 * decimal(value))); }

bool yes_no(string_view value) {
    if (value == "yes") return true;
    if (value == "no") return false;
    throw std::runtime_error("Ожидалось yes или no — " + string(value));
}

bool digits(string_view value) {
    return !value.empty() && value.find_first_not_of("0123456789") == string_view::npos;
}

bool country_tag(string_view value) {
    return value.size() == 3 && value.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") == string_view::npos;
}

struct Population {
    Number count = 0;
    std::array<Number, max_pop_types> literate{};

    Population& operator+=(const Population& other) {
        count += other.count;
        for (std::size_t i = 0; i < literate.size(); ++i) literate[i] += other.literate[i];
        return *this;
    }

    int literacy(const Population& incoming) const {
        const auto total = count + incoming.count;
        if (total == 0) return 0;
        Number value = 0;
        for (std::size_t i = 0; i < literate.size(); ++i) {
            value += (literate[i] + incoming.literate[i]) / total;
        }
        return static_cast<int>(std::clamp<Number>(value, 0, q15));
    }
};

struct Province {
    int id;
    string name;
    string owner;
    std::vector<string> cores;
    Population population;
    int colonial = 0;
};

struct State {
    int id;
    std::vector<int> provinces;
    int colonial;
    string region;
    Population population;
};

struct Country {
    string tag;
    string culture;
    int capital;
    bool civilized;
    string overlord;
    bool substate = false;
    std::vector<State> states;
    Population population;
    Population national;
};

struct World {
    string date;
    string player_tag;
    std::map<int, Province> provinces;
    std::map<string, Country, std::less<>> countries;
    std::map<int, string> regions;
    std::map<string, string, std::less<>> culture_groups;
    std::map<string, string, std::less<>> culture_unions;
    std::set<string, std::less<>> great_powers;
    std::map<int, const State*> province_states;
};

void read_save(World& world, const fs::path& path, const fs::path& root) {
    std::map<string, std::size_t, std::less<>> occupations;
    for (const auto& file : fs::directory_iterator(root / "poptypes")) {
        if (file.path().extension() == ".txt") {
            const auto index = occupations.size();
            if (index >= max_pop_types) throw std::runtime_error("Слишком много типов POP");
            occupations.emplace(file.path().stem().string(), index);
        }
    }
    if (occupations.empty()) throw std::runtime_error("Список профессий пуст");
    const auto source = cw::read(path);
    std::vector<int> great_power_ids;
    std::vector<std::tuple<string, string, bool>> subjects;

    cw::Parser(source).read_root([&](const Entry& entry) {
        const auto key = entry.key;
        if (key == "player") {
            world.player_tag = entry.value;
        } else if (key == "date") {
            world.date = entry.value;
        } else if (key == "great_nations") {
            for (const auto& item : entry.children) great_power_ids.push_back(integer(item.value));
        } else if (key == "diplomacy") {
            for (const auto& relation : entry.children) {
                if (relation.key == "vassal" || relation.key == "substate") {
                    subjects.emplace_back(relation.at("first").value, relation.at("second").value,
                                          relation.key == "substate");
                }
            }
        } else if (digits(key) && entry.block) {
            Province province{.id = static_cast<int>(integer(key)), .name = string(entry.get("name")),
                              .owner = string(entry.get("owner")), .cores = {}, .population = {},
                              .colonial = static_cast<int>(integer(entry.get("colonial", "0")))};
            for (const auto& item : entry.children) {
                if (item.key == "core") province.cores.emplace_back(item.value);
                const auto type = occupations.find(item.key);
                if (type == occupations.end()) continue;
                const auto size = integer(item.at("size").value);
                const auto literacy = decimal(item.get("literacy", "0"));
                if (size < 0 || size > INT32_MAX || literacy < 0 || literacy > 1) {
                    throw std::runtime_error("Недопустимый POP в провинции " + string(key));
                }
                province.population.count += size;
                province.population.literate[type->second] += size * std::llround(literacy * q15);
            }
            if (!world.provinces.emplace(province.id, std::move(province)).second) {
                throw std::runtime_error("Повторная провинция " + string(key));
            }
        } else if (country_tag(key) && entry.block) {
            Country country{.tag = string(key), .culture = string(entry.get("primary_culture")),
                            .capital = static_cast<int>(integer(entry.get("capital", "0"))),
                            .civilized = yes_no(entry.get("civilized", "no")), .overlord = {},
                            .states = {}, .population = {}, .national = {}};
            for (const auto& item : entry.children) {
                if (item.key != "state") continue;
                State state{.id = static_cast<int>(integer(item.at("id").at("id").value)), .provinces = {},
                            .colonial = static_cast<int>(integer(item.get("is_colonial", "0"))),
                            .region = {}, .population = {}};
                for (const auto& province : item.at("provinces").children) {
                    state.provinces.push_back(integer(province.value));
                }
                country.states.push_back(std::move(state));
            }
            if (!world.countries.emplace(country.tag, std::move(country)).second) {
                throw std::runtime_error("Повторная страна " + string(key));
            }
        }
    }, true);
    if (world.date.empty() || !world.countries.contains(world.player_tag)) {
        throw std::runtime_error("В сейве отсутствует дата или страна игрока");
    }
    for (const auto& [overlord, subject, substate] : subjects) {
        auto& country = world.countries.at(subject);
        country.overlord = overlord;
        country.substate = substate;
    }

    const auto countries = cw::read(root / "common/countries.txt");
    int id = 0;
    cw::Parser(countries).read_root([&](const Entry& entry) {
        if (!country_tag(entry.key)) return;
        ++id;
        if (std::ranges::find(great_power_ids, id) != great_power_ids.end()) {
            world.great_powers.emplace(entry.key);
        }
    });
    if (world.great_powers.size() != great_power_ids.size()) {
        throw std::runtime_error("Невозможно сопоставить great_nations с common/countries.txt");
    }
}

void aggregate(World& world, const fs::path& root) {
    const auto region_source = cw::read(root / "map/region.txt");
    cw::Parser(region_source).read_root([&](const Entry& region) {
        for (const auto& id : region.children) world.regions.emplace(integer(id.value), region.key);
    });
    const auto culture_source = cw::read(root / "common/cultures.txt");
    cw::Parser(culture_source).read_root([&](const Entry& group) {
        const auto union_tag = group.get("union");
        if (!union_tag.empty()) world.culture_unions.emplace(group.key, union_tag);
        for (const auto& culture : group.children) {
            if (culture.block) world.culture_groups.emplace(culture.key, group.key);
        }
    });

    for (auto& [tag, country] : world.countries) {
        for (auto& state : country.states) {
            if (state.provinces.empty()) throw std::runtime_error("Пустой регион " + tag);
            state.region = world.regions.at(state.provinces.front());
            for (const int id : state.provinces) {
                const auto& province = world.provinces.at(id);
                if (province.owner != tag || world.regions.at(id) != state.region ||
                    !world.province_states.emplace(id, &state).second) {
                    throw std::runtime_error("Несогласованное владение провинцией " + std::to_string(id));
                }
                state.population += province.population;
            }
            country.population += state.population;
            if (state.colonial == 0) country.national += state.population;
        }
    }
    for (const auto& [id, province] : world.provinces) {
        if (!province.owner.empty() && !world.province_states.contains(id)) {
            throw std::runtime_error("Провинция с владельцем отсутствует в регионах — " + std::to_string(id));
        }
    }
}

struct Scenario {
    bool civilized;
    bool nationalism;
    string war_policy;
};

struct Scope {
    const Country& country;
    const State* state = nullptr;
    const Province* province = nullptr;
};

class Conditions {
public:
    Conditions(const World& world, const Country& actor, const Scenario& scenario)
        : world_(world), actor_(actor), scenario_(scenario) {}

    bool all(const Entry& conditions, const Scope& scope) const {
        return std::ranges::all_of(conditions.children, [&](const Entry& child) { return check(child, scope); });
    }

private:
    const World& world_;
    const Country& actor_;
    const Scenario& scenario_;

    string_view culture_group(const Country& country) const {
        const auto found = world_.culture_groups.find(country.culture);
        return found == world_.culture_groups.end() ? string_view() : string_view(found->second);
    }

    string_view union_tag(const Country& country) const {
        const auto found = world_.culture_unions.find(culture_group(country));
        return found == world_.culture_unions.end() ? string_view() : string_view(found->second);
    }

    bool check(const Entry& rule, const Scope& scope) const {
        const auto key = rule.key;
        const auto value = rule.value;
        const auto& country = scope.country;
        if (key == "AND") return all(rule, scope);
        if (key == "NOT" || key == "not") return !all(rule, scope);
        if (key == "OR") {
            return std::ranges::any_of(rule.children, [&](const Entry& child) { return check(child, scope); });
        }
        // Запрошенная оценка не ограничивается текущей географической достижимостью.
        if (key == "neighbour" || key == "any_neighbor_province" || key == "num_of_ports" || key == "port") {
            return true;
        }
        if (key == "THIS" || key == "this") return all(rule, {actor_});
        if (key == "always") return yes_no(value);
        if (key == "civilized") return (country.tag == actor_.tag ? scenario_.civilized : country.civilized) == yes_no(value);
        if (key == "is_greater_power") return world_.great_powers.contains(country.tag) == yes_no(value);
        if (key == "nationalism_n_imperialism" && country.tag == actor_.tag) return scenario_.nationalism == (value == "1");
        if (key == "is_our_vassal" && value == "THIS") return actor_.overlord == country.tag;
        if (key == "is_independant") return country.overlord.empty() == yes_no(value);
        if (key == "is_substate") return country.substate == yes_no(value);
        if (key == "is_cultural_union") return (country.tag == union_tag(country)) == yes_no(value);
        if (key == "culture_has_union_tag") return !union_tag(country).empty() == yes_no(value);
        if (key == "is_culture_group" && value == "THIS") return culture_group(country) == culture_group(actor_);
        if (key == "this_culture_union" && value == "this_union") {
            return !union_tag(actor_).empty() && country.tag == union_tag(actor_);
        }
        if (key == "num_of_substates") {
            return std::ranges::count_if(world_.countries, [&](const auto& pair) {
                return pair.second.substate && pair.second.overlord == country.tag;
            }) >= integer(value);
        }
        if (key == "total_pops") {
            const auto& population = scope.province ? scope.province->population :
                                     scope.state ? scope.state->population : country.population;
            return population.count >= integer(value);
        }
        if (key == "number_of_states") return static_cast<Number>(country.states.size()) >= integer(value);
        if (key == "is_colonial" && scope.state) return (scope.state->colonial > 0) == yes_no(value);
        if (key == "is_capital" && scope.province) return (scope.province->id == country.capital) == yes_no(value);
        if (key == "is_core" && value == "THIS" && scope.province) {
            return std::ranges::find(scope.province->cores, actor_.tag) != scope.province->cores.end();
        }
        if (key == "any_core" && scope.province) {
            return std::ranges::any_of(scope.province->cores, [&](const string& tag) {
                const auto core = world_.countries.find(tag);
                return core != world_.countries.end() && all(rule, {core->second});
            });
        }
        if (key == "any_state") {
            return std::ranges::any_of(country.states, [&](const State& state) { return all(rule, {country, &state}); });
        }
        if (key == "any_owned_province") {
            const auto matches = [&](const State& state) {
                return std::ranges::any_of(state.provinces, [&](int id) {
                    return all(rule, {country, &state, &world_.provinces.at(id)});
                });
            };
            return scope.state ? matches(*scope.state) : std::ranges::any_of(country.states, matches);
        }
        if (key == "any_substate") {
            return std::ranges::any_of(world_.countries, [&](const auto& pair) {
                const auto& subject = pair.second;
                return subject.substate && subject.overlord == country.tag && all(rule, {subject});
            });
        }
        throw std::runtime_error("Неподдерживаемое условие КБ — " + string(key) + " = " + string(value));
    }
};

struct Goal {
    string_view key;
    const Entry* use;
    const Entry* states;
    bool annex;
    bool substate;
    int nominal;
    long double during_war;
    long double expected;
    bool formable;
};

long double expected_infamy(int nominal, int daily, int chance) {
    if (nominal == 0) return 0;
    if (daily <= 0 || chance < 0 || chance > 1000) throw std::runtime_error("Недопустимые параметры обоснования КБ");
    const auto probability = chance / 1000.0L;
    long double survives = 1;
    long double result = 0;
    // Прогресс хранится в тысячных долях процента, штраф — в тысячных ББ.
    for (Number progress = daily; progress < 100'000; progress += daily) {
        const auto penalty = nominal * (1000 - progress / 100) / 1000;
        result += survives * probability * penalty;
        survives *= 1 - probability;
    }
    return result / 1000;
}

std::map<string, int, std::less<>> read_defines(const fs::path& path) {
    const auto source = cw::read(path);
    std::map<string, int, std::less<>> values;
    constexpr std::array keys{"INFAMY_ANNEX", "INFAMY_DEMAND_STATE", "ADD_UNJUSTIFIED_GOAL_BADBOY",
                              "CB_GENERATION_BASE_SPEED", "CB_DETECTION_CHANCE_BASE"};
    auto remaining = string_view(source);
    while (!remaining.empty()) {
        auto line = remaining.substr(0, remaining.find('\n'));
        remaining.remove_prefix(std::min(line.size() + 1, remaining.size()));
        const auto first = line.find_first_not_of(" \t");
        if (first == string_view::npos) continue;
        line.remove_prefix(first);
        const auto split = line.find('=');
        if (split == string_view::npos) continue;
        const auto lhs = line.substr(0, split);
        const auto key = lhs.substr(0, lhs.find_first_of(" \t"));
        if (std::ranges::find(keys, key) == keys.end()) continue;
        line.remove_prefix(split + 1);
        line.remove_prefix(line.find_first_not_of(" \t"));
        const auto value = line.substr(0, line.find_first_of(" ,\t\r"));
        values.emplace(string(key), key == "CB_DETECTION_CHANCE_BASE" ? integer(value) : thousandths(value));
    }
    return values;
}

std::vector<Goal> goals(const Entry& rules, const fs::path& root, const Scenario& scenario) {
    const auto defines = read_defines(root / "common/defines.lua");
    const auto issues_source = cw::read(root / "common/issues.txt");
    const auto issues = cw::Parser(issues_source).tree();
    const auto modifiers_source = cw::read(root / "common/static_modifiers.txt");
    const auto modifiers = cw::Parser(modifiers_source).tree();
    const auto tech_source = cw::read(root / "technologies/culture_tech.txt");
    const auto tech = cw::Parser(tech_source).tree();

    const auto* war_policy = static_cast<const Entry*>(nullptr);
    for (const auto& issue : issues.children) {
        if (const auto* group = issue.find("war_policy")) war_policy = group;
    }
    if (!war_policy) throw std::runtime_error("Не найдена группа war_policy");
    int modifier = thousandths(war_policy->at(scenario.war_policy).get("cb_generation_speed_modifier", "0"));
    if (!scenario.civilized) modifier += thousandths(modifiers.at("unciv_nation").get("cb_generation_speed_modifier", "0"));
    if (scenario.nationalism) modifier += thousandths(tech.at("nationalism_n_imperialism").get("cb_creation_speed", "0"));

    std::vector<Goal> result;
    for (const auto& rule : rules.children) {
        const bool annex = rule.get("po_annex") == "yes";
        const bool demand = rule.get("po_demand_state") == "yes";
        if (!annex && !demand) continue;
        const bool always = rule.get("always") == "yes";
        const bool formable = !always && rule.get("constructing_cb", "yes") == "yes";
        // Здесь ранжируются воспроизводимые цели, доступные из обычного интерфейса.
        if (!always && !formable) continue;
        const auto* states = rule.find("allowed_states");
        const auto* substates = rule.find("allowed_substate_regions");
        if (demand && !states && !substates) throw std::runtime_error("Отсутствуют условия регионов " + string(rule.key));

        const int base = annex ? defines.at("INFAMY_ANNEX") : defines.at("INFAMY_DEMAND_STATE");
        const int nominal = base * thousandths(rule.at("badboy_factor").value) / 1000;
        const int speed = defines.at("CB_GENERATION_BASE_SPEED") * thousandths(rule.get("construction_speed", "1")) / 1000;
        const int daily = speed * (1000 + modifier) / 1000;
        const auto expected = formable ? expected_infamy(nominal, daily, defines.at("CB_DETECTION_CHANCE_BASE")) : 0;
        const auto full = always ? 0 : (static_cast<Number>(nominal) * defines.at("ADD_UNJUSTIFIED_GOAL_BADBOY") / 1000) / 1000.0L;
        result.push_back({rule.key, &rule.at("can_use"), states ? states : substates, annex,
                          substates != nullptr, nominal, full, expected, formable});
    }
    return result;
}

struct ProvincePrice {
    Number lower = 0;
    Number upper = INT64_MAX;
    long double infamy;
};

std::map<int, std::vector<ProvincePrice>> province_prices(const fs::path& path) {
    const auto source = cw::read(path);
    std::map<int, std::vector<ProvincePrice>> prices;
    cw::Parser(source).read_root([&](const Entry& group) {
        if (group.key != "political_decisions") return;
        for (const auto& decision : group.children) {
            constexpr string_view prefix = "get_province_";
            if (!decision.key.starts_with(prefix)) continue;
            const auto suffix = decision.key.substr(prefix.size());
            const auto id = suffix.substr(0, suffix.find('_'));
            ProvincePrice price{.infamy = decimal(decision.at("effect").at("badboy").value)};
            for (const auto& condition : decision.at("potential").at(id).children) {
                if (condition.key == "total_pops") price.lower = integer(condition.value);
                if (condition.key == "NOT" && condition.find("total_pops")) {
                    price.upper = integer(condition.at("total_pops").value);
                }
            }
            if (price.infamy < 0) throw std::runtime_error("Отрицательная стоимость решения " + string(decision.key));
            prices[integer(id)].push_back(price);
        }
    });
    if (prices.empty()) throw std::runtime_error("Отсутствуют решения о захвате провинций");
    for (auto& [id, tiers] : prices) {
        std::ranges::sort(tiers, {}, &ProvincePrice::lower);
        Number next = 0;
        for (const auto& tier : tiers) {
            if (tier.lower != next || tier.upper <= tier.lower) {
                throw std::runtime_error("Несогласованные диапазоны для провинции " + std::to_string(id));
            }
            next = tier.upper;
        }
        if (next != INT64_MAX) throw std::runtime_error("Нет верхнего диапазона для провинции " + std::to_string(id));
    }
    return prices;
}

enum class Subject { province, state, country };
enum class Route { decision, during_war, fabrication };

struct Candidate {
    Subject subject;
    int id;
    string_view owner;
    string_view name;
    Route route;
    string_view goal;
    string_view war_target;
    Number population;
    Number contributing;
    int literacy;
    int improvement;
    long double infamy;
};

struct Better {
    bool operator()(const Candidate& a, const Candidate& b) const {
        if ((a.infamy == 0) != (b.infamy == 0)) return a.infamy == 0;
        // При положительных ценах сравниваем отношения без предварительного деления.
        const auto left = a.improvement * b.infamy;
        const auto right = b.improvement * a.infamy;
        if (left != right) return left > right;
        if (a.improvement != b.improvement) return a.improvement > b.improvement;
        return std::tie(a.owner, a.subject, a.id, a.route, a.goal) <
               std::tie(b.owner, b.subject, b.id, b.route, b.goal);
    }
};

class Ranking {
public:
    explicit Ranking(std::size_t limit) : limit_(limit) {}

    void add(Candidate candidate) {
        if (heap_.size() == limit_) {
            if (!Better{}(candidate, heap_.top())) return;
            heap_.pop();
        }
        heap_.push(candidate);
    }

    std::vector<Candidate> sorted() {
        std::vector<Candidate> rows;
        while (!heap_.empty()) {
            rows.push_back(heap_.top());
            heap_.pop();
        }
        std::ranges::reverse(rows);
        return rows;
    }

private:
    std::size_t limit_;
    std::priority_queue<Candidate, std::vector<Candidate>, Better> heap_;
};

class Conquests {
public:
    Conquests(const World& world, const Country& actor, const Scenario& scenario, const std::vector<Goal>& goals)
        : world_(world), actor_(actor), scenario_(scenario), conditions_(world, actor, scenario), goals_(goals),
          baseline_(actor.national.literacy({})) {
        for (const auto& state : actor.states) own_regions_.emplace(state.region, state.colonial);
    }

    void evaluate(const std::map<int, std::vector<ProvincePrice>>& prices, Ranking& ranking) const {
        for (const auto& [tag, country] : world_.countries) {
            if (country.capital == 0 || tag == actor_.tag || (scenario_.civilized && !country.civilized)) continue;
            Population full_annexation;
            std::vector<const Goal*> annex_goals;
            for (const auto& goal : goals_) {
                if (goal.annex && conditions_.all(*goal.use, {country})) annex_goals.push_back(&goal);
            }
            for (const auto& state : country.states) {
                const bool contributes = receives_as_state(country, state);
                if (contributes) full_annexation += state.population;
                if (!contributes || (scenario_.civilized && state.colonial > 0)) continue;
                for (const int id : state.provinces) {
                    const auto& province = world_.provinces.at(id);
                    const auto improvement = actor_.national.literacy(province.population) - baseline_;
                    const auto price = prices.find(id);
                    if (improvement <= 0 || price == prices.end()) continue;
                    const auto& tiers = price->second;
                    const auto tier = std::ranges::find_if(tiers, [&](const ProvincePrice& range) {
                        return province.population.count >= range.lower && province.population.count < range.upper;
                    });
                    ranking.add({Subject::province, id, tag, province.name, Route::decision, {}, {},
                                 province.population.count, province.population.count, province.population.literacy({}),
                                 improvement, tier->infamy});
                }
                std::vector<const Goal*> state_goals;
                for (const auto& goal : goals_) {
                    if (goal.annex || (goal.substate && !country.substate)) continue;
                    const auto& target = goal.substate ? world_.countries.at(country.overlord) : country;
                    if (conditions_.all(*goal.use, {target}) && conditions_.all(*goal.states, {country, &state})) {
                        state_goals.push_back(&goal);
                    }
                }
                const bool last_state = country.states.size() == 1;
                // При захвате последнего региона со столицей po_demand_state аннексирует страну.
                if (last_state) {
                    annex_goals.insert(annex_goals.end(), state_goals.begin(), state_goals.end());
                } else {
                    add_goals(ranking, country, Subject::state, state.id, state.region,
                              state.population.count, state.population, state_goals);
                }
            }
            add_goals(ranking, country, Subject::country, country.capital, tag,
                      country.population.count, full_annexation, annex_goals);
        }
    }

private:
    const World& world_;
    const Country& actor_;
    const Scenario& scenario_;
    const Conditions conditions_;
    const std::vector<Goal>& goals_;
    const int baseline_;
    std::map<string_view, int> own_regions_;

    bool receives_as_state(const Country& source, const State& state) const {
        if (scenario_.civilized && !source.civilized) return false;
        const auto own = own_regions_.find(state.region);
        return own != own_regions_.end() ? own->second == 0 : state.colonial == 0;
    }

    void add_goals(Ranking& ranking, const Country& country, Subject subject, int id, string_view name,
                   Number population, const Population& incoming, const std::vector<const Goal*>& choices) const {
        const auto literacy = incoming.literacy({});
        const auto improvement = actor_.national.literacy(incoming) - baseline_;
        if (literacy <= baseline_ || improvement <= 0) return;

        const Goal* best_full = nullptr;
        const Goal* best_fabrication = nullptr;
        for (const auto* goal : choices) {
            if (!best_full || std::tie(goal->during_war, goal->key) < std::tie(best_full->during_war, best_full->key)) {
                best_full = goal;
            }
            if (goal->formable &&
                (!best_fabrication || std::tie(goal->expected, goal->key) < std::tie(best_fabrication->expected, best_fabrication->key))) {
                best_fabrication = goal;
            }
        }
        const auto add = [&](Route route, const Goal& goal, long double infamy) {
            ranking.add({subject, id, country.tag, name, route, goal.key,
                         goal.substate ? string_view(country.overlord) : string_view(country.tag),
                         population, incoming.count, literacy, improvement, infamy});
        };
        if (best_full) add(Route::during_war, *best_full, best_full->during_war);
        if (best_fabrication) add(Route::fabrication, *best_fabrication, best_fabrication->expected);
    }
};

std::map<string, string, std::less<>> localization(const fs::path& root) {
    std::vector<fs::path> files;
    for (const auto& file : fs::directory_iterator(root / "localisation")) {
        if (file.path().extension() == ".csv") files.push_back(file.path());
    }
    std::ranges::sort(files);
    std::map<string, string, std::less<>> labels;
    for (const auto& path : files) {
        const auto text = cw::read(path);
        auto remaining = string_view(text);
        if (remaining.starts_with("\xEF\xBB\xBF")) remaining.remove_prefix(3);
        while (!remaining.empty()) {
            auto line = remaining.substr(0, remaining.find('\n'));
            remaining.remove_prefix(std::min(line.size() + 1, remaining.size()));
            const auto semicolon = line.find(';');
            if (semicolon == string_view::npos || line.starts_with('#')) continue;
            const auto key = line.substr(0, semicolon);
            line.remove_prefix(semicolon + 1);
            const auto label = line.substr(0, line.find_first_of(";\r"));
            if (!label.empty() && label != "X") labels.insert_or_assign(string(key), string(label));
        }
    }
    return labels;
}

#ifdef _WIN32
string utf8(std::wstring_view value) {
    if (value.empty()) return {};
    const int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
                                         static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    if (!size) throw std::runtime_error("Не удалось преобразовать строку UTF-16");
    string result(size, '\0');
    if (!WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
                             static_cast<int>(value.size()), result.data(), size, nullptr, nullptr)) {
        throw std::runtime_error("Не удалось записать строку UTF-8");
    }
    return result;
}
#endif

string cp1251(string_view value) {
    if (value.empty()) return {};
#ifdef _WIN32
    std::wstring result(value.size(), L'\0');
    const int size = MultiByteToWideChar(1251, 0, value.data(), static_cast<int>(value.size()),
                                          result.data(), static_cast<int>(result.size()));
    if (!size) throw std::runtime_error("Ошибка преобразования локализации CP1251");
    return utf8(std::wstring_view(result.data(), size));
#else
    iconv_t codec = iconv_open("UTF-8", "CP1251");
    if (codec == reinterpret_cast<iconv_t>(-1)) throw std::runtime_error("Не удалось открыть CP1251");
    string result(value.size() * 3, '\0');
    auto* out = result.data();
    auto* in = const_cast<char*>(value.data());
    auto in_left = value.size();
    auto out_left = result.size();
    const auto converted = iconv(codec, &in, &in_left, &out, &out_left);
    iconv_close(codec);
    if (converted == static_cast<std::size_t>(-1)) {
        throw std::runtime_error("Ошибка преобразования локализации CP1251");
    }
    result.resize(result.size() - out_left);
    return result;
#endif
}

string md(string_view value) {
    string escaped;
    for (const char c : value) {
        if (c == '|' || c == '\\' || c == '`' || c == '<' || c == '>' || c == '[' || c == ']') escaped.push_back('\\');
        escaped.push_back(c);
    }
    return escaped;
}

void report(std::ostream& output, const World& world, const Country& actor, const Scenario& scenario, const std::vector<Candidate>& rows,
            const fs::path& root, string_view digest, string_view save_name, std::size_t limit) {
    const auto labels = localization(root);
    const auto label = [&](string_view key) {
        const auto found = labels.find(key);
        return found == labels.end() ? md(key) : md(cp1251(found->second));
    };
    const auto country_name = [&](string_view tag) { return label(tag) + " (" + string(tag) + ")"; };

    output << "# Повышение грамотности завоеваниями — " << country_name(actor.tag) << "\n\n"
              << "Сейв " << md(save_name) << " от " << world.date << ". SHA-256 `" << digest << "`.\n\n"
              << "Исходная грамотность **" << std::fixed << std::setprecision(8)
              << actor.national.literacy({}) * 100.0 / q15 << " %**. Учтено " << actor.national.count << " POP.\n\n"
              << "Сценарий: цивилизованность — " << (scenario.civilized ? "да" : "нет")
              << ", национализм и империализм — " << (scenario.nationalism ? "да" : "нет")
              << ", военная политика — " << label(scenario.war_policy) << ".\n\n"
              << "В таблице " << rows.size() << " из запрошенных " << limit
              << " строк. Каждая строка означает отдельное мгновенное присоединение. "
                 "В графе населения в скобках указано число POP, входящих в расчёт грамотности после захвата, "
                 "если оно отличается от общего. Грамотность территории рассчитана для этих POP.\n\n"
              << "Цена во время войны указана для обычной войны по номиналу. Для обоснования приведено "
                 "матожидание при постоянной скорости, без временных событий и иных модификаторов. "
                 "Граница, порты и текущая оккупация в отборе не участвуют. "
                 "Знак ∞ означает положительный прирост при нулевой цене.\n\n"
              << "| № | Территория | Владелец | Способ | Население POP | Грамотность, % | Прирост, п. п. | ББ | п. п./ББ |\n"
                 "|--:|:-----------|:---------|:-------|--------------:|----------------:|--------------:|---:|---------:|\n";
    std::size_t place = 0;
    for (const auto& row : rows) {
        string name;
        if (row.subject == Subject::province) {
            name = row.name.empty() ? label("PROV" + std::to_string(row.id)) : md(cp1251(row.name));
            name += " (провинция " + std::to_string(row.id) + ")";
        } else if (row.subject == Subject::state) {
            name = label(row.name) + " (регион)";
        } else {
            name = label(row.owner) + " (вся страна)";
        }
        string route;
        if (row.route == Route::decision) {
            route = "Решение";
        } else {
            route = row.route == Route::during_war ? "Во время войны" : "Обоснование";
            route += " · " + label(row.goal) + " (`" + string(row.goal) + "`)";
            if (row.war_target != row.owner) route += " против " + country_name(row.war_target);
        }
        output << "| " << ++place << " | " << name << " | " << country_name(row.owner)
                  << " | " << route << " | " << row.population;
        if (row.population != row.contributing) output << " (" << row.contributing << ")";
        const auto increase = row.improvement * 100.0L / q15;
        output << " | " << std::setprecision(5) << row.literacy * 100.0 / q15
                  << " | +" << std::setprecision(6) << increase << " | " << row.infamy << " | ";
        if (row.infamy == 0) output << "∞";
        else output << std::setprecision(8) << increase / row.infamy;
        output << " |\n";
    }
}

int run(const std::vector<string>& argv) {
    try {
        if (argv.size() < 6 || argv.size() % 2 != 0) throw std::runtime_error("Запустите утилиту через run.sh");
        const fs::path path = fs::u8path(argv[1]);
        const fs::path root = fs::u8path(argv[2]);
        std::size_t limit = 50;
        string_view civilized = "auto";
        bool nationalism = false;
        string policy = "jingoism";
        for (std::size_t i = 6; i < argv.size(); i += 2) {
            const string_view key = argv[i];
            const string_view value = argv[i + 1];
            if (key == "--top") {
                const auto top = integer(value);
                if (top < 1) throw std::runtime_error("--top должен быть положительным целым числом");
                limit = top;
            } else if (key == "--civilized") {
                civilized = value;
                if (civilized != "auto") yes_no(civilized);
            } else if (key == "--nationalism-imperialism") {
                nationalism = yes_no(value);
            } else if (key == "--war-policy") {
                policy = value;
            } else {
                throw std::runtime_error("Неизвестный параметр " + string(key));
            }
        }

        World world;
        read_save(world, path, root);
        aggregate(world, root);
        const auto& actor = world.countries.at(world.player_tag);
        const Scenario scenario{civilized == "auto" ? actor.civilized : yes_no(civilized), nationalism, policy};
        const auto goal_source = cw::read(root / "common/cb_types.txt");
        const auto rules = cw::Parser(goal_source).tree();
        const auto possible_goals = goals(rules, root, scenario);
        const auto prices = province_prices(root / "decisions/get_province.txt");
        Ranking ranking(limit);
        Conquests(world, actor, scenario, possible_goals).evaluate(prices, ranking);
        std::ofstream output(fs::u8path(argv[5]), std::ios::binary);
        report(output, world, actor, scenario, ranking.sorted(), root, argv[3], argv[4], limit);
        output.close();
        if (!output) throw std::runtime_error("Не удалось записать отчёт");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "Ошибка — " << error.what() << '\n';
        return 1;
    }
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    try {
        std::vector<string> arguments;
        for (int i = 0; i < argc; ++i) arguments.push_back(utf8(argv[i]));
        return run(arguments);
    } catch (const std::exception& error) {
        std::cerr << "Ошибка — " << error.what() << '\n';
        return 1;
    }
}
#else
int main(int argc, char** argv) { return run({argv, argv + argc}); }
#endif
