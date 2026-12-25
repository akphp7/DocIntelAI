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


def test_each_company_is_searched_without_the_other_ones_name() -> None:
    amazon, google = plan_searches("Compare AWS and Google Cloud revenue in 2024")
    assert amazon.filters.ticker == "AMZN" and "Google" not in amazon.text
    assert google.filters.ticker == "GOOGL" and "AWS" not in google.text
    assert "Google Cloud revenue" in google.text


def test_follow_up_about_the_same_company_keeps_the_year() -> None:
    previous = "Compare AWS and Google Cloud in 2024"
    [search] = plan_searches("What reasons did Amazon give for the AWS growth?", previous)
    assert search.filters.fiscal_years == [2024]


def test_follow_up_about_a_new_company_does_not_take_the_year() -> None:
    [search] = plan_searches("What are Apple's main risks?", "AWS revenue in 2024?")
    assert search.filters.fiscal_years is None


def test_comparison_of_several_measures_is_split() -> None:
    searches = plan_searches("Compare AWS and Google Cloud in 2024: revenue, operating income")
    assert [s.text for s in searches[2:]] == [
        "AWS revenue 2024",
        "AWS operating income 2024",
        "Google Cloud revenue 2024",
        "Google Cloud operating income 2024",
    ]


def test_wide_comparison_is_not_split_into_too_many_searches() -> None:
    searches = plan_searches("Compare Apple, Amazon and Microsoft revenue and net income in 2024")
    assert len(searches) == 3
