#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

#include "tokenx_c2c/matching_engine.hpp"
#include "tokenx_c2c/order_book.hpp"
#include "tokenx_c2c/settlement_engine.hpp"
#include "tokenx_c2c/types.hpp"
#include "tokenx_c2c/valuation.hpp"

namespace {

using namespace tokenx::c2c;

class PyRef {
 public:
  explicit PyRef(PyObject* ptr = nullptr) : ptr_(ptr) {}
  ~PyRef() { Py_XDECREF(ptr_); }
  PyRef(const PyRef&) = delete;
  PyRef& operator=(const PyRef&) = delete;
  PyRef(PyRef&& other) noexcept : ptr_(other.ptr_) { other.ptr_ = nullptr; }
  PyRef& operator=(PyRef&& other) noexcept {
    if (this != &other) {
      Py_XDECREF(ptr_);
      ptr_ = other.ptr_;
      other.ptr_ = nullptr;
    }
    return *this;
  }
  PyObject* get() const { return ptr_; }
  PyObject* release() {
    PyObject* tmp = ptr_;
    ptr_ = nullptr;
    return tmp;
  }
  explicit operator bool() const { return ptr_ != nullptr; }

 private:
  PyObject* ptr_;
};

bool dict_set_steal(PyObject* dict, const char* key, PyObject* val) {
  if (!val) {
    return false;
  }
  int rc = PyDict_SetItemString(dict, key, val);
  Py_DECREF(val);
  return rc == 0;
}

std::string require_str_attr(PyObject* dict, const char* key) {
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || !PyUnicode_Check(val)) {
    throw std::invalid_argument(std::string("missing or non-string field: ") + key);
  }
  const char* s = PyUnicode_AsUTF8(val);
  if (!s) {
    throw std::invalid_argument(std::string("invalid UTF-8 field: ") + key);
  }
  return std::string(s);
}

std::int64_t require_i64_attr(PyObject* dict, const char* key) {
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val) {
    throw std::invalid_argument(std::string("missing integer field: ") + key);
  }
  long long v = PyLong_AsLongLong(val);
  if (v == -1 && PyErr_Occurred()) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid integer field: ") + key);
  }
  return static_cast<std::int64_t>(v);
}

std::int64_t optional_i64_attr(PyObject* dict, const char* key, std::int64_t fallback) {
  if (!dict || dict == Py_None) {
    return fallback;
  }
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || val == Py_None) {
    return fallback;
  }
  long long v = PyLong_AsLongLong(val);
  if (v == -1 && PyErr_Occurred()) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid integer field: ") + key);
  }
  return static_cast<std::int64_t>(v);
}

double optional_f64_attr(PyObject* dict, const char* key, double fallback) {
  if (!dict || dict == Py_None) {
    return fallback;
  }
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || val == Py_None) {
    return fallback;
  }
  double v = PyFloat_AsDouble(val);
  if (v == -1.0 && PyErr_Occurred()) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid float field: ") + key);
  }
  return v;
}

WeeklyValuationParams parse_weekly_params(PyObject* params_obj) {
  WeeklyValuationParams params;
  if (!params_obj || params_obj == Py_None) {
    return params;
  }
  if (!PyDict_Check(params_obj)) {
    throw std::invalid_argument("params must be a dict or None");
  }
  params.tasks_per_hour = optional_f64_attr(params_obj, "tasks_per_hour", params.tasks_per_hour);
  params.value_per_task_fen = optional_i64_attr(params_obj, "value_per_task_fen", params.value_per_task_fen);
  params.fixed_cost_fen = optional_i64_attr(params_obj, "fixed_cost_fen", params.fixed_cost_fen);

  PyObject* scenarios_obj = PyDict_GetItemString(params_obj, "scenarios");
  if (scenarios_obj && scenarios_obj != Py_None) {
    if (!PyList_Check(scenarios_obj) && !PyTuple_Check(scenarios_obj)) {
      throw std::invalid_argument("scenarios must be a sequence");
    }
    PyRef seq(PySequence_Fast(scenarios_obj, "scenarios must be a sequence"));
    if (!seq) {
      throw std::invalid_argument("failed to iterate scenarios");
    }
    params.scenarios.clear();
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    for (Py_ssize_t i = 0; i < n; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(seq.get(), i);
      if (!PyDict_Check(item)) {
        throw std::invalid_argument("each scenario must be a dict");
      }
      WeeklyScenario sc;
      sc.name = require_str_attr(item, "name");
      sc.cost_bp = require_i64_attr(item, "cost_bp");
      sc.prob_bps = require_i64_attr(item, "prob_bps");
      params.scenarios.push_back(std::move(sc));
    }
  }
  return params;
}

FixedValuationParams parse_fixed_params(PyObject* params_obj) {
  FixedValuationParams params;
  if (!params_obj || params_obj == Py_None) {
    return params;
  }
  if (!PyDict_Check(params_obj)) {
    throw std::invalid_argument("params must be a dict or None");
  }
  params.value_per_1000_points_fen =
      optional_i64_attr(params_obj, "value_per_1000_points_fen", params.value_per_1000_points_fen);
  params.max_points_per_hour =
      optional_i64_attr(params_obj, "max_points_per_hour", params.max_points_per_hour);
  params.fixed_cost_fen =
      optional_i64_attr(params_obj, "fixed_cost_fen", params.fixed_cost_fen);
  return params;
}

PyObject* valuation_to_pydict(const ValuationResult& r) {
  PyRef out(PyDict_New());
  if (!out) return nullptr;

  const char* ctype = (r.contract_type == ContractType::WEEKLY) ? "WEEKLY" : "FIXED";
  if (!dict_set_steal(out.get(), "contract_type", PyUnicode_FromString(ctype))) return nullptr;
  if (!dict_set_steal(out.get(), "available_units", PyLong_FromLongLong(r.available_units))) return nullptr;
  if (!dict_set_steal(out.get(), "available_minutes", PyLong_FromLongLong(r.available_minutes))) return nullptr;
  if (!dict_set_steal(out.get(), "ask_price_fen", PyLong_FromLongLong(r.ask_price_fen))) return nullptr;
  if (!dict_set_steal(out.get(), "gross_expected_value_fen", PyLong_FromLongLong(r.gross_expected_value_fen)))
    return nullptr;
  if (!dict_set_steal(out.get(), "max_bid_fen", PyLong_FromLongLong(r.max_bid_fen))) return nullptr;
  if (!dict_set_steal(out.get(), "conservative_gross_value_fen", PyLong_FromLongLong(r.conservative_gross_value_fen)))
    return nullptr;
  if (!dict_set_steal(out.get(), "conservative_max_bid_fen", PyLong_FromLongLong(r.conservative_max_bid_fen)))
    return nullptr;
  if (!dict_set_steal(out.get(), "expected_profit_fen", PyLong_FromLongLong(r.expected_profit_fen))) return nullptr;
  if (!dict_set_steal(out.get(), "expected_usable_units", PyFloat_FromDouble(r.expected_usable_units)))
    return nullptr;
  if (!dict_set_steal(out.get(), "expected_tasks", PyFloat_FromDouble(r.expected_tasks))) return nullptr;

  PyRef scenarios_list(PyList_New(static_cast<Py_ssize_t>(r.scenarios.size())));
  if (!scenarios_list) return nullptr;
  for (std::size_t i = 0; i < r.scenarios.size(); ++i) {
    const auto& sc = r.scenarios[i];
    PyRef d(PyDict_New());
    if (!d) return nullptr;
    if (!dict_set_steal(d.get(), "name", PyUnicode_FromString(sc.name.c_str()))) return nullptr;
    if (!dict_set_steal(d.get(), "cost_bp", PyLong_FromLongLong(sc.cost_bp))) return nullptr;
    if (!dict_set_steal(d.get(), "prob_bps", PyLong_FromLongLong(sc.prob_bps))) return nullptr;
    if (!dict_set_steal(d.get(), "tasks", PyLong_FromLongLong(sc.tasks))) return nullptr;
    if (!dict_set_steal(d.get(), "usable_units", PyLong_FromLongLong(sc.usable_units))) return nullptr;
    if (!dict_set_steal(d.get(), "gross_value_fen", PyLong_FromLongLong(sc.gross_value_fen))) return nullptr;
    PyList_SET_ITEM(scenarios_list.get(), static_cast<Py_ssize_t>(i), d.release());
  }
  if (!dict_set_steal(out.get(), "scenarios", scenarios_list.release())) return nullptr;
  return out.release();
}

PyObject* curve_to_pylist(const std::vector<CurvePoint>& curve) {
  PyRef list(PyList_New(static_cast<Py_ssize_t>(curve.size())));
  if (!list) return nullptr;
  for (std::size_t i = 0; i < curve.size(); ++i) {
    const auto& p = curve[i];
    PyRef d(PyDict_New());
    if (!d) return nullptr;
    if (!dict_set_steal(d.get(), "minutes", PyLong_FromLongLong(p.minutes))) return nullptr;
    if (!dict_set_steal(d.get(), "max_bid_fen", PyLong_FromLongLong(p.max_bid_fen))) return nullptr;
    if (!dict_set_steal(d.get(), "conservative_max_bid_fen", PyLong_FromLongLong(p.conservative_max_bid_fen)))
      return nullptr;
    if (!dict_set_steal(d.get(), "expected_profit_fen", PyLong_FromLongLong(p.expected_profit_fen))) return nullptr;
    if (!dict_set_steal(d.get(), "expected_usable_units", PyFloat_FromDouble(p.expected_usable_units))) return nullptr;
    PyList_SET_ITEM(list.get(), static_cast<Py_ssize_t>(i), d.release());
  }
  return list.release();
}

PyObject* py_value_weekly(PyObject* /*self*/, PyObject* args) {
  long long available_bp = 0;
  long long available_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(args, "LLL|O", &available_bp, &available_minutes, &ask_price_fen, &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_weekly_params(params_obj);
    auto res = evaluate_weekly(available_bp, available_minutes, ask_price_fen, params);
    return valuation_to_pydict(res);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_value_weekly_curve(PyObject* /*self*/, PyObject* args) {
  long long available_bp = 0;
  long long max_minutes = 0;
  long long step_minutes = 15;
  long long highlight_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(
          args, "LLLLL|O", &available_bp, &max_minutes, &step_minutes, &highlight_minutes, &ask_price_fen, &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_weekly_params(params_obj);
    auto curve = build_weekly_curve(available_bp, max_minutes, step_minutes, highlight_minutes, ask_price_fen, params);
    return curve_to_pylist(curve);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_value_fixed(PyObject* /*self*/, PyObject* args) {
  long long available_points = 0;
  long long available_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(args, "LLL|O", &available_points, &available_minutes, &ask_price_fen, &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_fixed_params(params_obj);
    auto res = evaluate_fixed(available_points, available_minutes, ask_price_fen, params);
    return valuation_to_pydict(res);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_value_fixed_curve(PyObject* /*self*/, PyObject* args) {
  long long available_points = 0;
  long long max_minutes = 0;
  long long step_minutes = 15;
  long long highlight_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(
          args,
          "LLLLL|O",
          &available_points,
          &max_minutes,
          &step_minutes,
          &highlight_minutes,
          &ask_price_fen,
          &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_fixed_params(params_obj);
    auto curve = build_fixed_curve(available_points, max_minutes, step_minutes, highlight_minutes, ask_price_fen, params);
    return curve_to_pylist(curve);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_rank_sell_orders(PyObject* /*self*/, PyObject* args) {
  PyObject* seq_obj = nullptr;
  if (!PyArg_ParseTuple(args, "O", &seq_obj)) {
    return nullptr;
  }
  try {
    PyRef seq(PySequence_Fast(seq_obj, "orders must be a sequence"));
    if (!seq) return nullptr;
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    std::vector<OrderBookEntry> entries;
    entries.reserve(static_cast<std::size_t>(n));
    for (Py_ssize_t i = 0; i < n; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(seq.get(), i);
      if (!PyDict_Check(item)) {
        throw std::invalid_argument("each order entry must be a dict");
      }
      OrderBookEntry e;
      e.order_id = require_str_attr(item, "order_id");
      e.plan_id = require_str_attr(item, "plan_id");
      std::string ctype = require_str_attr(item, "contract_type");
      e.contract_type = (ctype == "WEEKLY") ? ContractType::WEEKLY : ContractType::FIXED;
      e.quantity_units = require_i64_attr(item, "quantity_units");
      e.quota_expires_at_s = require_i64_attr(item, "quota_expires_at_s");
      e.ask_price_fen = require_i64_attr(item, "ask_price_fen");
      e.created_at_ms = require_i64_attr(item, "created_at_ms");
      e.priority_seq = optional_i64_attr(item, "priority_seq", 0);
      entries.push_back(std::move(e));
    }
    auto ranked = rank_sell_orders(std::move(entries));
    PyRef out(PyList_New(static_cast<Py_ssize_t>(ranked.size())));
    if (!out) return nullptr;
    for (std::size_t i = 0; i < ranked.size(); ++i) {
      PyRef d(PyDict_New());
      if (!d) return nullptr;
      if (!dict_set_steal(d.get(), "order_id", PyUnicode_FromString(ranked[i].order_id.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "spec_key", PyUnicode_FromString(ranked[i].spec_key.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "spec_rank", PyLong_FromLong(ranked[i].spec_rank))) return nullptr;
      PyList_SET_ITEM(out.get(), static_cast<Py_ssize_t>(i), d.release());
    }
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_compute_delivery_deadline(PyObject* /*self*/, PyObject* args) {
  long long accepted_at_s = 0;
  long long quota_expires_at_s = 0;
  long long min_remaining_s = 0;
  long long max_wait_s = kMaxDeliveryWaitSeconds;
  if (!PyArg_ParseTuple(args, "LLL|L", &accepted_at_s, &quota_expires_at_s, &min_remaining_s, &max_wait_s)) {
    return nullptr;
  }
  auto res = compute_delivery_deadline(accepted_at_s, quota_expires_at_s, min_remaining_s, max_wait_s);
  PyRef out(PyDict_New());
  if (!out) return nullptr;
  if (!dict_set_steal(out.get(), "accepted", PyBool_FromLong(res.accepted ? 1 : 0))) return nullptr;
  if (!dict_set_steal(out.get(), "error_code", PyUnicode_FromString(res.error_code.c_str()))) return nullptr;
  if (!dict_set_steal(out.get(), "error_message", PyUnicode_FromString(res.error_message.c_str()))) return nullptr;
  if (!dict_set_steal(out.get(), "delivery_deadline_at_s", PyLong_FromLongLong(res.delivery_deadline_at_s)))
    return nullptr;
  if (!dict_set_steal(out.get(), "effective_remaining_s", PyLong_FromLongLong(res.effective_remaining_s)))
    return nullptr;
  return out.release();
}

PyObject* py_verify_settlement(PyObject* /*self*/, PyObject* args) {
  PyObject* payload = nullptr;
  if (!PyArg_ParseTuple(args, "O", &payload)) {
    return nullptr;
  }
  try {
    if (!PyDict_Check(payload)) {
      throw std::invalid_argument("settlement check payload must be a dict");
    }
    SettlementCheckInput in;
    in.now_s = require_i64_attr(payload, "now_s");
    in.delivery_deadline_at_s = require_i64_attr(payload, "delivery_deadline_at_s");
    in.expected_original_units = require_i64_attr(payload, "expected_original_units");
    in.actual_original_units = require_i64_attr(payload, "actual_original_units");
    in.expected_quantity_units = require_i64_attr(payload, "expected_quantity_units");
    in.actual_deliverable_units = require_i64_attr(payload, "actual_deliverable_units");
    in.expected_plan_tier = require_str_attr(payload, "expected_plan_tier");
    in.actual_plan_tier = require_str_attr(payload, "actual_plan_tier");
    in.expected_shared_pool_key = require_str_attr(payload, "expected_shared_pool_key");
    in.actual_shared_pool_key = require_str_attr(payload, "actual_shared_pool_key");
    in.expected_cycle_id = require_str_attr(payload, "expected_cycle_id");
    in.actual_cycle_id = require_str_attr(payload, "actual_cycle_id");
    in.expected_rule_version = require_str_attr(payload, "expected_rule_version");
    in.actual_rule_version = require_str_attr(payload, "actual_rule_version");
    in.expected_quota_expires_at_s = require_i64_attr(payload, "expected_quota_expires_at_s");
    in.actual_quota_expires_at_s = require_i64_attr(payload, "actual_quota_expires_at_s");

    auto res = verify_settlement(in);
    PyRef out(PyDict_New());
    if (!out) return nullptr;
    if (!dict_set_steal(out.get(), "passed", PyBool_FromLong(res.passed ? 1 : 0))) return nullptr;
    if (!dict_set_steal(out.get(), "failure_code", PyUnicode_FromString(res.failure_code.c_str()))) return nullptr;
    if (!dict_set_steal(out.get(), "failure_reason", PyUnicode_FromString(res.failure_reason.c_str()))) return nullptr;

    PyRef checks(PyList_New(static_cast<Py_ssize_t>(res.checks.size())));
    if (!checks) return nullptr;
    for (std::size_t i = 0; i < res.checks.size(); ++i) {
      const auto& c = res.checks[i];
      PyRef item(PyDict_New());
      if (!item) return nullptr;
      if (!dict_set_steal(item.get(), "code", PyUnicode_FromString(c.code.c_str()))) return nullptr;
      if (!dict_set_steal(item.get(), "label", PyUnicode_FromString(c.label.c_str()))) return nullptr;
      if (!dict_set_steal(item.get(), "passed", PyBool_FromLong(c.passed ? 1 : 0))) return nullptr;
      if (!dict_set_steal(item.get(), "expected", PyUnicode_FromString(c.expected.c_str()))) return nullptr;
      if (!dict_set_steal(item.get(), "actual", PyUnicode_FromString(c.actual.c_str()))) return nullptr;
      PyList_SET_ITEM(checks.get(), static_cast<Py_ssize_t>(i), item.release());
    }
    if (!dict_set_steal(out.get(), "checks", checks.release())) return nullptr;
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

std::int64_t require_strict_i64_attr(PyObject* dict, const char* key) {
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || PyBool_Check(val) || !PyLong_Check(val)) {
    throw std::invalid_argument(std::string("field must be a strict integer: ") + key);
  }
  int overflow = 0;
  long long v = PyLong_AsLongLongAndOverflow(val, &overflow);
  if (overflow != 0 || (v == -1 && PyErr_Occurred())) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("integer out of range for field: ") + key);
  }
  return static_cast<std::int64_t>(v);
}

std::string optional_str_attr(PyObject* dict, const char* key, const std::string& fallback = "") {
  if (!dict || dict == Py_None) return fallback;
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || val == Py_None) return fallback;
  if (!PyUnicode_Check(val)) {
    throw std::invalid_argument(std::string("non-string field: ") + key);
  }
  const char* s = PyUnicode_AsUTF8(val);
  if (!s) throw std::invalid_argument(std::string("invalid UTF-8 field: ") + key);
  return std::string(s);
}

bool optional_bool_attr(PyObject* dict, const char* key, bool fallback = false) {
  if (!dict || dict == Py_None) return fallback;
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || val == Py_None) return fallback;
  int truth = PyObject_IsTrue(val);
  if (truth < 0) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid bool field: ") + key);
  }
  return truth == 1;
}

std::vector<BidTier> parse_bid_tiers(PyObject* tiers_obj) {
  if (!tiers_obj || (!PyList_Check(tiers_obj) && !PyTuple_Check(tiers_obj))) {
    throw std::invalid_argument("tiers must be a list or tuple");
  }
  PyRef seq(PySequence_Fast(tiers_obj, "tiers must be a sequence"));
  if (!seq) throw std::invalid_argument("failed to iterate tiers");
  Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
  std::vector<BidTier> out;
  out.reserve(static_cast<std::size_t>(n));
  for (Py_ssize_t i = 0; i < n; ++i) {
    PyObject* item = PySequence_Fast_GET_ITEM(seq.get(), i);
    if (!PyDict_Check(item)) {
      throw std::invalid_argument("each tier must be a dict");
    }
    BidTier t;
    t.min_remaining_s = require_strict_i64_attr(item, "min_remaining_s");
    t.limit_fen = require_strict_i64_attr(item, "limit_fen");
    out.push_back(t);
  }
  return out;
}

MatchBidCandidate parse_bid_candidate(PyObject* d) {
  if (!PyDict_Check(d)) throw std::invalid_argument("bid candidate must be a dict");
  MatchBidCandidate b;
  b.buy_order_id = optional_str_attr(d, "buy_order_id", "PREVIEW-BID");
  b.buyer_user_id = require_str_attr(d, "buyer_user_id");
  b.plan_id = require_str_attr(d, "plan_id");
  std::string ctype = require_str_attr(d, "contract_type");
  b.contract_type = (ctype == "WEEKLY") ? ContractType::WEEKLY : ContractType::FIXED;
  b.quantity_units = require_strict_i64_attr(d, "quantity_units");
  b.plan_tier = require_str_attr(d, "plan_tier");
  b.model_scope = require_str_attr(d, "model_scope");
  b.shared_pool_key = optional_str_attr(d, "shared_pool_key", "");
  b.rule_version = require_str_attr(d, "rule_version");
  b.status = optional_str_attr(d, "status", "OPEN");
  b.expires_at_s = require_strict_i64_attr(d, "expires_at_s");
  b.max_limit_fen = require_strict_i64_attr(d, "max_limit_fen");
  b.reserved_fen = optional_i64_attr(d, "reserved_fen", b.max_limit_fen);
  b.priority_seq = optional_i64_attr(d, "priority_seq", 0);
  PyObject* tiers_obj = PyDict_GetItemString(d, "tiers");
  b.tiers = parse_bid_tiers(tiers_obj);
  return b;
}

MatchAskCandidate parse_ask_candidate(PyObject* d) {
  if (!PyDict_Check(d)) throw std::invalid_argument("ask candidate must be a dict");
  MatchAskCandidate a;
  a.order_id = optional_str_attr(d, "order_id", "PREVIEW-ASK");
  a.lot_id = optional_str_attr(d, "lot_id", "");
  a.seller_user_id = require_str_attr(d, "seller_user_id");
  a.plan_id = require_str_attr(d, "plan_id");
  std::string ctype = require_str_attr(d, "contract_type");
  a.contract_type = (ctype == "WEEKLY") ? ContractType::WEEKLY : ContractType::FIXED;
  a.quantity_units = require_strict_i64_attr(d, "quantity_units");
  a.plan_tier = require_str_attr(d, "plan_tier");
  a.model_scope = require_str_attr(d, "model_scope");
  a.shared_pool_key = optional_str_attr(d, "shared_pool_key", "");
  a.rule_version = require_str_attr(d, "rule_version");
  a.status = optional_str_attr(d, "status", "OPEN");
  a.ask_price_fen = require_strict_i64_attr(d, "ask_price_fen");
  a.listing_expires_at_s = require_strict_i64_attr(d, "listing_expires_at_s");
  a.quota_expires_at_s = require_strict_i64_attr(d, "quota_expires_at_s");
  a.seller_available_units = optional_i64_attr(d, "seller_available_units", a.quantity_units);
  a.frozen_units = optional_i64_attr(d, "frozen_units", 0);
  a.has_buyer = optional_bool_attr(d, "has_buyer", false);
  a.priority_seq = optional_i64_attr(d, "priority_seq", 0);
  return a;
}

PyObject* pair_eval_to_pydict(const PairEvaluation& ev) {
  PyRef d(PyDict_New());
  if (!d) return nullptr;
  if (!dict_set_steal(d.get(), "eligible", PyBool_FromLong(ev.eligible ? 1 : 0))) return nullptr;
  if (!dict_set_steal(d.get(), "reject_code", PyUnicode_FromString(ev.reject_code.c_str()))) return nullptr;
  if (!dict_set_steal(d.get(), "reject_reason", PyUnicode_FromString(ev.reject_reason.c_str()))) return nullptr;
  if (!dict_set_steal(d.get(), "buy_order_id", PyUnicode_FromString(ev.buy_order_id.c_str()))) return nullptr;
  if (!dict_set_steal(d.get(), "order_id", PyUnicode_FromString(ev.order_id.c_str()))) return nullptr;
  if (!dict_set_steal(d.get(), "delivery_deadline_at_s", PyLong_FromLongLong(ev.delivery_deadline_at_s)))
    return nullptr;
  if (!dict_set_steal(d.get(), "effective_remaining_s", PyLong_FromLongLong(ev.effective_remaining_s)))
    return nullptr;
  if (!dict_set_steal(d.get(), "quota_expires_at_s", PyLong_FromLongLong(ev.quota_expires_at_s))) return nullptr;
  if (!dict_set_steal(d.get(), "matched_tier_index", PyLong_FromLong(ev.matched_tier_index))) return nullptr;
  if (!dict_set_steal(d.get(), "matched_tier_min_remaining_s", PyLong_FromLongLong(ev.matched_tier_min_remaining_s)))
    return nullptr;
  if (!dict_set_steal(d.get(), "effective_bid_fen", PyLong_FromLongLong(ev.effective_bid_fen))) return nullptr;
  if (!dict_set_steal(d.get(), "ask_price_fen", PyLong_FromLongLong(ev.ask_price_fen))) return nullptr;
  if (!dict_set_steal(d.get(), "savings_fen", PyLong_FromLongLong(ev.savings_fen))) return nullptr;
  if (!dict_set_steal(d.get(), "locked_price_fen", PyLong_FromLongLong(ev.locked_price_fen))) return nullptr;
  if (!dict_set_steal(d.get(), "counterparty_priority_seq", PyLong_FromLongLong(ev.counterparty_priority_seq)))
    return nullptr;
  return d.release();
}

PyObject* match_decision_to_pydict(const MatchDecision& dec) {
  PyRef out(PyDict_New());
  if (!out) return nullptr;
  if (!dict_set_steal(out.get(), "matched", PyBool_FromLong(dec.matched ? 1 : 0))) return nullptr;
  if (!dict_set_steal(out.get(), "taker_side", PyUnicode_FromString(dec.taker_side.c_str()))) return nullptr;
  if (!dict_set_steal(out.get(), "unmatched_reason", PyUnicode_FromString(dec.unmatched_reason.c_str())))
    return nullptr;
  if (dec.matched) {
    PyObject* sel = pair_eval_to_pydict(dec.selected);
    if (!dict_set_steal(out.get(), "selected", sel)) return nullptr;
  } else {
    Py_INCREF(Py_None);
    if (!dict_set_steal(out.get(), "selected", Py_None)) return nullptr;
  }

  PyRef cands(PyList_New(static_cast<Py_ssize_t>(dec.candidates.size())));
  if (!cands) return nullptr;
  for (std::size_t i = 0; i < dec.candidates.size(); ++i) {
    PyObject* item = pair_eval_to_pydict(dec.candidates[i]);
    if (!item) return nullptr;
    PyList_SET_ITEM(cands.get(), static_cast<Py_ssize_t>(i), item);
  }
  if (!dict_set_steal(out.get(), "candidates", cands.release())) return nullptr;
  return out.release();
}

PyObject* py_validate_bid_tiers(PyObject* /*self*/, PyObject* args) {
  PyObject* tiers_obj = nullptr;
  if (!PyArg_ParseTuple(args, "O", &tiers_obj)) return nullptr;
  try {
    auto tiers = parse_bid_tiers(tiers_obj);
    auto res = validate_bid_tiers(tiers);
    PyRef out(PyDict_New());
    if (!out) return nullptr;
    if (!dict_set_steal(out.get(), "valid", PyBool_FromLong(res.valid ? 1 : 0))) return nullptr;
    if (!dict_set_steal(out.get(), "error_code", PyUnicode_FromString(res.error_code.c_str()))) return nullptr;
    if (!dict_set_steal(out.get(), "error_message", PyUnicode_FromString(res.error_message.c_str()))) return nullptr;
    if (!dict_set_steal(out.get(), "min_remaining_s", PyLong_FromLongLong(res.min_remaining_s))) return nullptr;
    if (!dict_set_steal(out.get(), "max_limit_fen", PyLong_FromLongLong(res.max_limit_fen))) return nullptr;
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_evaluate_pair(PyObject* /*self*/, PyObject* args) {
  long long now_s = 0;
  PyObject* bid_obj = nullptr;
  PyObject* ask_obj = nullptr;
  if (!PyArg_ParseTuple(args, "LOO", &now_s, &bid_obj, &ask_obj)) return nullptr;
  try {
    auto bid = parse_bid_candidate(bid_obj);
    auto ask = parse_ask_candidate(ask_obj);
    auto ev = evaluate_pair(now_s, bid, ask);
    return pair_eval_to_pydict(ev);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_match_incoming_bid(PyObject* /*self*/, PyObject* args) {
  long long now_s = 0;
  PyObject* bid_obj = nullptr;
  PyObject* asks_obj = nullptr;
  if (!PyArg_ParseTuple(args, "LOO", &now_s, &bid_obj, &asks_obj)) return nullptr;
  try {
    auto bid = parse_bid_candidate(bid_obj);
    PyRef seq(PySequence_Fast(asks_obj, "asks must be a sequence"));
    if (!seq) return nullptr;
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    std::vector<MatchAskCandidate> asks;
    asks.reserve(static_cast<std::size_t>(n));
    for (Py_ssize_t i = 0; i < n; ++i) {
      asks.push_back(parse_ask_candidate(PySequence_Fast_GET_ITEM(seq.get(), i)));
    }
    auto dec = match_incoming_bid(now_s, bid, asks);
    return match_decision_to_pydict(dec);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_match_incoming_ask(PyObject* /*self*/, PyObject* args) {
  long long now_s = 0;
  PyObject* ask_obj = nullptr;
  PyObject* bids_obj = nullptr;
  if (!PyArg_ParseTuple(args, "LOO", &now_s, &ask_obj, &bids_obj)) return nullptr;
  try {
    auto ask = parse_ask_candidate(ask_obj);
    PyRef seq(PySequence_Fast(bids_obj, "bids must be a sequence"));
    if (!seq) return nullptr;
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    std::vector<MatchBidCandidate> bids;
    bids.reserve(static_cast<std::size_t>(n));
    for (Py_ssize_t i = 0; i < n; ++i) {
      bids.push_back(parse_bid_candidate(PySequence_Fast_GET_ITEM(seq.get(), i)));
    }
    auto dec = match_incoming_ask(now_s, ask, bids);
    return match_decision_to_pydict(dec);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_project_bids_for_expiry(PyObject* /*self*/, PyObject* args) {
  long long now_s = 0;
  long long ref_expiry_s = 0;
  PyObject* bids_obj = nullptr;
  if (!PyArg_ParseTuple(args, "LLO", &now_s, &ref_expiry_s, &bids_obj)) return nullptr;
  try {
    PyRef seq(PySequence_Fast(bids_obj, "bids must be a sequence"));
    if (!seq) return nullptr;
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    std::vector<MatchBidCandidate> bids;
    bids.reserve(static_cast<std::size_t>(n));
    for (Py_ssize_t i = 0; i < n; ++i) {
      bids.push_back(parse_bid_candidate(PySequence_Fast_GET_ITEM(seq.get(), i)));
    }
    auto projected = project_bids_for_expiry(now_s, ref_expiry_s, bids);
    PyRef out(PyList_New(static_cast<Py_ssize_t>(projected.size())));
    if (!out) return nullptr;
    for (std::size_t i = 0; i < projected.size(); ++i) {
      const auto& p = projected[i];
      PyRef d(PyDict_New());
      if (!d) return nullptr;
      if (!dict_set_steal(d.get(), "buy_order_id", PyUnicode_FromString(p.buy_order_id.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "buyer_user_id", PyUnicode_FromString(p.buyer_user_id.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "eligible", PyBool_FromLong(p.eligible ? 1 : 0))) return nullptr;
      if (!dict_set_steal(d.get(), "reject_code", PyUnicode_FromString(p.reject_code.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "reject_reason", PyUnicode_FromString(p.reject_reason.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "delivery_deadline_at_s", PyLong_FromLongLong(p.delivery_deadline_at_s)))
        return nullptr;
      if (!dict_set_steal(d.get(), "effective_remaining_s", PyLong_FromLongLong(p.effective_remaining_s)))
        return nullptr;
      if (!dict_set_steal(d.get(), "matched_tier_index", PyLong_FromLong(p.matched_tier_index))) return nullptr;
      if (!dict_set_steal(d.get(), "matched_tier_min_remaining_s", PyLong_FromLongLong(p.matched_tier_min_remaining_s)))
        return nullptr;
      if (!dict_set_steal(d.get(), "effective_bid_fen", PyLong_FromLongLong(p.effective_bid_fen))) return nullptr;
      if (!dict_set_steal(d.get(), "max_limit_fen", PyLong_FromLongLong(p.max_limit_fen))) return nullptr;
      if (!dict_set_steal(d.get(), "expires_at_s", PyLong_FromLongLong(p.expires_at_s))) return nullptr;
      if (!dict_set_steal(d.get(), "priority_seq", PyLong_FromLongLong(p.priority_seq))) return nullptr;
      PyList_SET_ITEM(out.get(), static_cast<Py_ssize_t>(i), d.release());
    }
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_verify_conservation(PyObject* /*self*/, PyObject* args) {
  long long initial_total_cash_fen = 0;
  PyObject* wallets_obj = nullptr;
  PyObject* lots_obj = nullptr;
  PyObject* expected_frozen_obj = Py_None;
  if (!PyArg_ParseTuple(args, "LOO|O", &initial_total_cash_fen, &wallets_obj, &lots_obj, &expected_frozen_obj)) {
    return nullptr;
  }
  try {
    PyRef wseq(PySequence_Fast(wallets_obj, "wallets must be a sequence"));
    PyRef lseq(PySequence_Fast(lots_obj, "lots must be a sequence"));
    if (!wseq || !lseq) return nullptr;
    const bool has_expected_frozen = (expected_frozen_obj && expected_frozen_obj != Py_None);
    if (has_expected_frozen && !PyDict_Check(expected_frozen_obj)) {
      throw std::invalid_argument("expected_frozen_by_user must be a dict or None");
    }

    std::vector<WalletSnapshot> wallets;
    Py_ssize_t nw = PySequence_Fast_GET_SIZE(wseq.get());
    wallets.reserve(static_cast<std::size_t>(nw));
    for (Py_ssize_t i = 0; i < nw; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(wseq.get(), i);
      if (!PyDict_Check(item)) throw std::invalid_argument("wallet item must be dict");
      WalletSnapshot ws;
      ws.user_id = require_str_attr(item, "user_id");
      ws.available_fen = require_i64_attr(item, "available_fen");
      ws.frozen_fen = require_i64_attr(item, "frozen_fen");
      if (has_expected_frozen) {
        ws.check_expected_frozen = true;
        ws.expected_frozen_fen = optional_i64_attr(expected_frozen_obj, ws.user_id.c_str(), 0);
      }
      wallets.push_back(std::move(ws));
    }

    std::vector<LotSnapshot> lots;
    Py_ssize_t nl = PySequence_Fast_GET_SIZE(lseq.get());
    lots.reserve(static_cast<std::size_t>(nl));
    for (Py_ssize_t i = 0; i < nl; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(lseq.get(), i);
      if (!PyDict_Check(item)) throw std::invalid_argument("lot item must be dict");
      lots.push_back(LotSnapshot{
          require_str_attr(item, "lot_id"),
          require_i64_attr(item, "initial_units"),
          require_i64_attr(item, "seller_available_units"),
          require_i64_attr(item, "frozen_units"),
          require_i64_attr(item, "buyer_available_units"),
          require_i64_attr(item, "consumed_units"),
          require_i64_attr(item, "expired_units"),
      });
    }

    auto res = verify_conservation(initial_total_cash_fen, wallets, lots);
    PyRef out(PyDict_New());
    if (!out) return nullptr;
    if (!dict_set_steal(out.get(), "ok", PyBool_FromLong(res.ok ? 1 : 0))) return nullptr;
    if (!dict_set_steal(out.get(), "initial_total_cash_fen", PyLong_FromLongLong(res.initial_total_cash_fen)))
      return nullptr;
    if (!dict_set_steal(out.get(), "total_available_cash_fen", PyLong_FromLongLong(res.total_available_cash_fen)))
      return nullptr;
    if (!dict_set_steal(out.get(), "total_frozen_cash_fen", PyLong_FromLongLong(res.total_frozen_cash_fen)))
      return nullptr;

    PyRef viol(PyList_New(static_cast<Py_ssize_t>(res.violations.size())));
    if (!viol) return nullptr;
    for (std::size_t i = 0; i < res.violations.size(); ++i) {
      PyList_SET_ITEM(viol.get(), static_cast<Py_ssize_t>(i), PyUnicode_FromString(res.violations[i].c_str()));
    }
    if (!dict_set_steal(out.get(), "violations", viol.release())) return nullptr;
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyMethodDef kCoreMethods[] = {
    {"value_weekly", py_value_weekly, METH_VARARGS, "Evaluate WEEKLY bp quota valuation."},
    {"value_weekly_curve", py_value_weekly_curve, METH_VARARGS, "Build WEEKLY valuation vs time curve."},
    {"value_fixed", py_value_fixed, METH_VARARGS, "Evaluate FIXED point quota valuation."},
    {"value_fixed_curve", py_value_fixed_curve, METH_VARARGS, "Build FIXED valuation vs time curve."},
    {"rank_sell_orders", py_rank_sell_orders, METH_VARARGS, "Rank open sell orders by price-time priority."},
    {"compute_delivery_deadline", py_compute_delivery_deadline, METH_VARARGS, "Compute delivery deadline D."},
    {"verify_settlement", py_verify_settlement, METH_VARARGS, "Verify 7 delivery settlement conditions."},
    {"verify_conservation", py_verify_conservation, METH_VARARGS, "Verify cash, per-wallet frozen, and quota conservation."},
    {"validate_bid_tiers", py_validate_bid_tiers, METH_VARARGS, "Validate 1..8 stepped bid tiers."},
    {"evaluate_pair", py_evaluate_pair, METH_VARARGS, "Evaluate canonical pairwise matchability for (BID, ASK)."},
    {"match_incoming_bid", py_match_incoming_bid, METH_VARARGS, "Match incoming BID against candidate resting ASKs."},
    {"match_incoming_ask", py_match_incoming_ask, METH_VARARGS, "Match incoming ASK against candidate resting BIDs."},
    {"project_bids_for_expiry", py_project_bids_for_expiry, METH_VARARGS, "Project resting BIDs for a reference expiry E."},
    {nullptr, nullptr, 0, nullptr},
};

struct PyModuleDef kCoreModule = {
    PyModuleDef_HEAD_INIT,
    "_tokenx_c2c_core",
    "TokenX v0.1 C++20 C2C Quota Market Deterministic Trading Kernel",
    -1,
    kCoreMethods,
    nullptr,
    nullptr,
    nullptr,
    nullptr,
};

}  // namespace

PyMODINIT_FUNC PyInit__tokenx_c2c_core(void) {
  return PyModule_Create(&kCoreModule);
}
