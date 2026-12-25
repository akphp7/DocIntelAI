from app.assistant.query_plan import find_years, plan_searches


def test_single_company_question_gets_filters() -> None:
    [search] = plan_searches("What were Google Cloud's revenues in fiscal 2024?")
    assert search.filters.ticker == "GOOGL"
    assert search.filters.fiscal_years == [2024]


def test_comparison_searches_each_company() -> None:
    searches = plan_searches("Compare Apple and Microsoft R&D in 2023")
    assert [s.filters.ticker for s in searches] == ["AAPL", "MSFT"]


def test_year_range_is_expanded() -> None:
    assert find_years("from 2021–2023") == [2021, 2022, 2023]


def test_follow_up_keeps_company_and_topic_but_uses_new_year() -> None:
    [search] = plan_searches("What about 2023?", "What was AWS revenue in 2024?")
    assert search.filters.ticker == "AMZN"
    assert search.filters.fiscal_years == [2023]
    assert "AWS revenue" in search.text


def test_general_question_has_no_filters() -> None:
    [search] = plan_searches("Which risks do these filings describe?")
    assert search.filters is None
