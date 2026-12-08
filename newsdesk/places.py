"""Where a story happens, and where an outlet is based, as one of ten world regions.

A headline's places are found by name (countries, their adjectives, capitals and a few
leaders and big cities), case-sensitive and whole-word, so "Chad" the name is not matched
(only "Chadian" and "N'Djamena" are). It is a rough guide for the "My news" page, not a
geocoder: a headline can mention several regions, or none.
"""
import re

REGIONS = [   # key, label, tile on the schematic map (x, y, w, h in a 640 x 340 box)
    ("NA", "North America", (10, 10, 170, 110)),
    ("LA", "Latin America", (60, 130, 120, 200)),
    ("EU", "Europe", (200, 10, 130, 90)),
    ("RU", "Russia & Central Asia", (340, 10, 290, 80)),
    ("ME", "Middle East & N. Africa", (200, 110, 160, 80)),
    ("AF", "Sub-Saharan Africa", (210, 200, 140, 130)),
    ("SA", "South Asia", (370, 100, 115, 90)),
    ("EA", "East Asia", (495, 100, 135, 90)),
    ("SE", "Southeast Asia", (420, 200, 150, 65)),
    ("OC", "Oceania", (500, 275, 130, 55)),
]
LABEL = {k: label for k, label, _ in REGIONS}

# region: {ISO code: [names, adjectives, capitals, cities, leaders]}
PLACES = {
    "NA": {"US": ["US", "U.S.", "USA", "United States", "America", "American", "Americans", "Washington", "White House",
                  "Pentagon", "Congress", "Senate", "Trump", "New York", "California", "Texas", "Florida", "Chicago"],
           "CA": ["Canada", "Canadian", "Ottawa", "Toronto", "Montreal", "Quebec", "Carney"]},
    "LA": {"MX": ["Mexico", "Mexican", "Sheinbaum"], "BR": ["Brazil", "Brazilian", "Lula", "Brasília", "São Paulo", "Rio de Janeiro"],
           "AR": ["Argentina", "Argentine", "Argentinian", "Buenos Aires", "Milei"], "CL": ["Chile", "Chilean", "Santiago"],
           "CO": ["Colombia", "Colombian", "Bogotá", "Petro"], "PE": ["Peru", "Peruvian", "Lima"],
           "VE": ["Venezuela", "Venezuelan", "Caracas", "Maduro"], "CU": ["Cuba", "Cuban", "Havana"],
           "BO": ["Bolivia", "Bolivian"], "EC": ["Ecuador", "Ecuadorian", "Quito"], "UY": ["Uruguay", "Uruguayan"],
           "PY": ["Paraguay", "Paraguayan"], "HT": ["Haiti", "Haitian"], "NI": ["Nicaragua", "Nicaraguan"],
           "SV": ["El Salvador", "Salvadoran", "Bukele"], "GT": ["Guatemala", "Guatemalan"], "HN": ["Honduras", "Honduran"],
           "PA": ["Panama", "Panamanian"], "DO": ["Dominican Republic"], "JM": ["Jamaica", "Jamaican"],
           "CR": ["Costa Rica"], "XX": ["Latin America", "Caribbean"]},
    "EU": {"GB": ["UK", "U.K.", "Britain", "British", "England", "English", "Scotland", "Scottish", "Wales", "Welsh",
                  "London", "Starmer", "Downing Street", "Westminster"],
           "IE": ["Ireland", "Irish", "Dublin"], "FR": ["France", "French", "Paris", "Macron", "Élysée", "Marseille", "Lyon"],
           "DE": ["Germany", "German", "Berlin", "Merz", "Bundestag", "Munich"], "IT": ["Italy", "Italian", "Rome", "Meloni", "Milan"],
           "ES": ["Spain", "Spanish", "Madrid", "Barcelona", "Sánchez", "Catalonia", "Catalan"], "PT": ["Portugal", "Portuguese", "Lisbon"],
           "NL": ["Netherlands", "Dutch", "Amsterdam", "The Hague"], "BE": ["Belgium", "Belgian", "Brussels"],
           "CH": ["Switzerland", "Swiss", "Geneva", "Zurich", "Bern"], "AT": ["Austria", "Austrian", "Vienna"],
           "PL": ["Poland", "Polish", "Warsaw"], "CZ": ["Czech", "Czechia", "Prague"], "SK": ["Slovakia", "Slovak"],
           "HU": ["Hungary", "Hungarian", "Budapest", "Orbán"], "RO": ["Romania", "Romanian", "Bucharest"],
           "BG": ["Bulgaria", "Bulgarian", "Sofia"], "GR": ["Greece", "Greek", "Athens"],
           "RS": ["Serbia", "Serbian", "Belgrade"], "HR": ["Croatia", "Croatian"], "BA": ["Bosnia", "Bosnian", "Sarajevo"],
           "XK": ["Kosovo"], "AL": ["Albania", "Albanian"], "MK": ["North Macedonia"], "ME": ["Montenegro"],
           "SI": ["Slovenia", "Slovenian"], "MD": ["Moldova", "Moldovan"],
           "UA": ["Ukraine", "Ukrainian", "Ukrainians", "Kyiv", "Kiev", "Zelensky", "Zelenskyy", "Kharkiv", "Odesa", "Donbas", "Crimea"],
           "BY": ["Belarus", "Belarusian", "Minsk", "Lukashenko"],
           "SE": ["Sweden", "Swedish", "Stockholm"], "NO": ["Norway", "Norwegian", "Oslo"], "DK": ["Denmark", "Danish", "Copenhagen"],
           "FI": ["Finland", "Finnish", "Helsinki"], "IS": ["Iceland", "Icelandic"], "GL": ["Greenland"],
           "EE": ["Estonia", "Estonian"], "LV": ["Latvia", "Latvian"], "LT": ["Lithuania", "Lithuanian"],
           "CY": ["Cyprus", "Cypriot"], "MT": ["Malta", "Maltese"], "LU": ["Luxembourg"],
           "XX": ["Europe", "European", "EU", "E.U.", "Eurozone", "NATO"]},
    "RU": {"RU": ["Russia", "Russian", "Russians", "Moscow", "Kremlin", "Putin", "St Petersburg", "Siberia"],
           "KZ": ["Kazakhstan", "Kazakh"], "UZ": ["Uzbekistan", "Uzbek"], "KG": ["Kyrgyzstan", "Kyrgyz"],
           "TJ": ["Tajikistan", "Tajik"], "TM": ["Turkmenistan", "Turkmen"], "AZ": ["Azerbaijan", "Azerbaijani", "Baku"],
           "AM": ["Armenia", "Armenian", "Yerevan"], "GE": ["Tbilisi", "Georgian Dream"], "MN": ["Mongolia", "Mongolian"],
           "XX": ["Central Asia", "Caucasus"]},
    "ME": {"IL": ["Israel", "Israeli", "Israelis", "Jerusalem", "Tel Aviv", "Netanyahu", "IDF"],
           "PS": ["Gaza", "Gazan", "Palestine", "Palestinian", "Palestinians", "West Bank", "Hamas", "Ramallah"],
           "LB": ["Lebanon", "Lebanese", "Beirut", "Hezbollah"], "SY": ["Syria", "Syrian", "Damascus", "Aleppo"],
           "JO": ["Jordanian", "Amman"], "IQ": ["Iraq", "Iraqi", "Baghdad", "Kurdistan"],
           "IR": ["Iran", "Iranian", "Tehran", "Khamenei"], "SA": ["Saudi", "Saudi Arabia", "Riyadh", "MBS"],
           "AE": ["UAE", "Emirates", "Emirati", "Dubai", "Abu Dhabi"], "QA": ["Qatar", "Qatari", "Doha"],
           "KW": ["Kuwait", "Kuwaiti"], "BH": ["Bahrain", "Bahraini"], "OM": ["Oman", "Omani"],
           "YE": ["Yemen", "Yemeni", "Houthi", "Houthis", "Sanaa"], "TR": ["Turkey", "Türkiye", "Turkish", "Ankara", "Istanbul", "Erdogan", "Erdoğan"],
           "EG": ["Egypt", "Egyptian", "Cairo", "Sisi"], "LY": ["Libya", "Libyan", "Tripoli"], "TN": ["Tunisia", "Tunisian"],
           "DZ": ["Algeria", "Algerian", "Algiers"], "MA": ["Morocco", "Moroccan", "Rabat"],
           "XX": ["Middle East", "Gulf", "North Africa", "Arab"]},
    "AF": {"NG": ["Nigeria", "Nigerian", "Abuja", "Lagos"], "ZA": ["South Africa", "South African", "Johannesburg", "Cape Town", "Pretoria", "Ramaphosa"],
           "KE": ["Kenya", "Kenyan", "Nairobi"], "ET": ["Ethiopia", "Ethiopian", "Addis Ababa", "Tigray"],
           "SD": ["Sudan", "Sudanese", "Khartoum", "Darfur", "RSF"], "SS": ["South Sudan"], "SO": ["Somalia", "Somali", "Mogadishu"],
           "CD": ["Congo", "Congolese", "DRC", "Kinshasa", "Goma"], "UG": ["Uganda", "Ugandan", "Kampala"],
           "TZ": ["Tanzania", "Tanzanian"], "RW": ["Rwanda", "Rwandan", "Kigali"], "GH": ["Ghana", "Ghanaian", "Accra"],
           "SN": ["Senegal", "Senegalese", "Dakar"], "ML": ["Mali", "Malian", "Bamako"], "BF": ["Burkina Faso", "Burkinabe"],
           "NE": ["Niger", "Nigerien", "Niamey"], "TD": ["Chadian", "N'Djamena"], "CM": ["Cameroon", "Cameroonian"],
           "CI": ["Ivory Coast", "Côte d'Ivoire", "Ivorian"], "AO": ["Angola", "Angolan"], "MZ": ["Mozambique", "Mozambican"],
           "ZW": ["Zimbabwe", "Zimbabwean", "Harare"], "ZM": ["Zambia", "Zambian"], "MW": ["Malawi", "Malawian"],
           "MG": ["Madagascar", "Malagasy"], "BW": ["Botswana"], "NA": ["Namibia", "Namibian"], "ER": ["Eritrea", "Eritrean"],
           "XX": ["Africa", "African", "Sahel", "Sub-Saharan"]},
    "SA": {"IN": ["India", "Indian", "Indians", "New Delhi", "Delhi", "Mumbai", "Modi", "Bengaluru", "Kolkata", "Kashmir"],
           "PK": ["Pakistan", "Pakistani", "Islamabad", "Karachi", "Lahore"], "BD": ["Bangladesh", "Bangladeshi", "Dhaka"],
           "LK": ["Sri Lanka", "Sri Lankan", "Colombo"], "NP": ["Nepal", "Nepali", "Nepalese", "Kathmandu"],
           "AF": ["Afghanistan", "Afghan", "Kabul", "Taliban"], "BT": ["Bhutan"], "MV": ["Maldives"]},
    "EA": {"CN": ["China", "Chinese", "Beijing", "Shanghai", "Xi Jinping", "Xi", "Hong Kong", "Shenzhen", "Xinjiang", "Tibet"],
           "TW": ["Taiwan", "Taiwanese", "Taipei"], "JP": ["Japan", "Japanese", "Tokyo", "Osaka"],
           "KR": ["South Korea", "South Korean", "Seoul"], "KP": ["North Korea", "North Korean", "Pyongyang", "Kim Jong Un"],
           "XX": ["Korea", "Korean"]},
    "SE": {"ID": ["Indonesia", "Indonesian", "Jakarta", "Prabowo"], "PH": ["Philippines", "Philippine", "Filipino", "Manila", "Marcos"],
           "VN": ["Vietnam", "Vietnamese", "Hanoi"], "TH": ["Thailand", "Thai", "Bangkok"], "MY": ["Malaysia", "Malaysian", "Kuala Lumpur"],
           "SG": ["Singapore", "Singaporean"], "MM": ["Myanmar", "Burma", "Burmese", "Yangon"], "KH": ["Cambodia", "Cambodian", "Phnom Penh"],
           "LA": ["Laos", "Lao"], "TL": ["Timor-Leste", "East Timor"], "XX": ["ASEAN", "Southeast Asia"]},
    "OC": {"AU": ["Australia", "Australian", "Canberra", "Sydney", "Melbourne", "Albanese"],
           "NZ": ["New Zealand", "Wellington", "Auckland"], "PG": ["Papua New Guinea"], "FJ": ["Fiji", "Fijian"],
           "XX": ["Pacific Islands", "Solomon Islands", "Vanuatu", "Samoa", "Tonga"]},
}

ISO_REGION = {iso: reg for reg, d in PLACES.items() for iso in d if iso != "XX"}
ISO_REGION.update({"GE": "RU"})
TLD = {"uk": "GB", "fr": "FR", "de": "DE", "in": "IN", "au": "AU", "ca": "CA", "jp": "JP", "it": "IT", "es": "ES",
       "nl": "NL", "be": "BE", "ch": "CH", "at": "AT", "ie": "IE", "pl": "PL", "ru": "RU", "ua": "UA", "il": "IL",
       "za": "ZA", "ng": "NG", "ke": "KE", "pk": "PK", "bd": "BD", "lk": "LK", "np": "NP", "cn": "CN", "hk": "CN",
       "tw": "TW", "kr": "KR", "sg": "SG", "my": "MY", "ph": "PH", "id": "ID", "th": "TH", "vn": "VN", "nz": "NZ",
       "br": "BR", "ar": "AR", "mx": "MX", "cl": "CL", "co": "CO", "pe": "PE", "qa": "QA", "ae": "AE", "sa": "SA",
       "eg": "EG", "tr": "TR", "gr": "GR", "pt": "PT", "se": "SE", "no": "NO", "dk": "DK", "fi": "FI", "cz": "CZ",
       "hu": "HU", "ro": "RO", "rs": "RS", "gh": "GH", "ug": "UG", "tz": "TZ", "et": "ET", "lb": "LB", "ir": "IR"}

_names = sorted(((n, reg) for reg, d in PLACES.items() for names in d.values() for n in names), key=lambda x: -len(x[0]))
_PATTERN = re.compile(r"(?<![\w.])(" + "|".join(re.escape(n) for n, _ in _names) + r")(?![\w])")
_NAME_REGION = dict(_names)


def regions_in(text):
    """The regions a headline mentions, e.g. {'EU', 'RU'} for 'Putin warns NATO'."""
    return {_NAME_REGION[m] for m in _PATTERN.findall(text or "")}


def outlet_region(src):
    """Where an outlet is based: its country, else its web address's country ending."""
    if not src:
        return None
    iso = (src.get("country") or "").upper()
    if not iso:
        for dom in src.get("domains") or []:
            tld = dom.rsplit(".", 1)[-1].lower()
            if tld in TLD:
                iso = TLD[tld]
                break
    return ISO_REGION.get(iso)
