import { useEffect, useRef, useState } from 'react';
import { searchLocations } from '../../services/geocodingApi';
import { CrosshairIcon, SearchIcon } from '../icons/Icons';
import './LocationSearch.css';

const SEARCH_DEBOUNCE_MS = 400;

export function LocationSearch({ onSelectLocation, onUseMyLocation, inputRef }) {
  const containerRef = useRef(null);
  const requestAbortRef = useRef(null);

  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [isSearching, setIsSearching] = useState(false);
  const [searchError, setSearchError] = useState(null);
  const [isOpen, setIsOpen] = useState(false);
  const [highlightedIndex, setHighlightedIndex] = useState(-1);

  useEffect(() => {
    function handleOutsideClick(event) {
      if (containerRef.current && !containerRef.current.contains(event.target)) {
        setIsOpen(false);
      }
    }
    document.addEventListener('mousedown', handleOutsideClick);
    return () => document.removeEventListener('mousedown', handleOutsideClick);
  }, []);

  useEffect(() => {
    const trimmed = query.trim();

    if (requestAbortRef.current) {
      requestAbortRef.current.abort();
    }

    if (trimmed.length < 2) {
      return undefined;
    }

    const controller = new AbortController();
    requestAbortRef.current = controller;

    const timerId = window.setTimeout(() => {
      setIsSearching(true);
      setSearchError(null);
      setIsOpen(true);

      searchLocations({ query: trimmed, limit: 6, signal: controller.signal })
        .then((items) => {
          setResults(items);
          setHighlightedIndex(items.length > 0 ? 0 : -1);
          setIsSearching(false);
        })
        .catch((err) => {
          if (err.name === 'AbortError') {
            return;
          }
          setResults([]);
          setHighlightedIndex(-1);
          setSearchError(err.message || 'Location search failed.');
          setIsSearching(false);
        });
    }, SEARCH_DEBOUNCE_MS);

    return () => {
      window.clearTimeout(timerId);
      controller.abort();
    };
  }, [query]);

  function handleInputChange(event) {
    const nextValue = event.target.value;
    setQuery(nextValue);
    if (nextValue.trim().length < 2) {
      setResults([]);
      setSearchError(null);
      setIsSearching(false);
      setIsOpen(false);
      setHighlightedIndex(-1);
    }
  }

  function handleSelect(place) {
    if (requestAbortRef.current) {
      requestAbortRef.current.abort();
    }
    setQuery('');
    setResults([]);
    setSearchError(null);
    setIsOpen(false);
    setHighlightedIndex(-1);
    onSelectLocation(place);
  }

  function handleKeyDown(event) {
    if (!isOpen || results.length === 0) {
      if (event.key === 'Escape') {
        setIsOpen(false);
      }
      return;
    }

    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setHighlightedIndex((prev) => (prev + 1) % results.length);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setHighlightedIndex((prev) => (prev <= 0 ? results.length - 1 : prev - 1));
    } else if (event.key === 'Enter' && highlightedIndex >= 0) {
      event.preventDefault();
      handleSelect(results[highlightedIndex]);
    } else if (event.key === 'Escape') {
      setIsOpen(false);
    }
  }

  const trimmedQuery = query.trim();
  const showDropdown = isOpen && trimmedQuery.length >= 2;

  return (
    <div className="location-search" ref={containerRef}>
      <form
        className="location-search__form"
        role="search"
        onSubmit={(e) => e.preventDefault()}
        aria-label="Search city or location"
      >
        <label htmlFor="location-search-input" className="sr-only">
          Search city or location
        </label>
        <span className="location-search__icon">
          <SearchIcon size={16} />
        </span>
        <input
          ref={inputRef}
          id="location-search-input"
          type="search"
          className="location-search__input"
          value={query}
          onChange={handleInputChange}
          onFocus={() => {
            if (trimmedQuery.length >= 2) {
              setIsOpen(true);
            }
          }}
          onKeyDown={handleKeyDown}
          placeholder="Search city or location..."
          autoComplete="off"
          aria-expanded={showDropdown}
          aria-controls="location-search-listbox"
          aria-autocomplete="list"
        />
        <button
          type="button"
          className="location-search__gps-btn"
          onClick={onUseMyLocation}
          title="Use browser GPS location"
          aria-label="Use browser GPS location"
        >
          <CrosshairIcon size={15} />
        </button>
      </form>

      {showDropdown && (
        <div className="location-search__dropdown">
          {isSearching && <p className="location-search__status">Searching locations...</p>}

          {!isSearching && searchError && (
            <p className="location-search__status location-search__status--error" role="alert">
              {searchError}
            </p>
          )}

          {!isSearching && !searchError && results.length === 0 && (
            <p className="location-search__status">No matching locations found.</p>
          )}

          {!isSearching && !searchError && results.length > 0 && (
            <ul
              id="location-search-listbox"
              className="location-search__list"
              role="listbox"
              aria-label="Location suggestions"
            >
              {results.map((item, idx) => (
                <li key={item.id} role="option" aria-selected={idx === highlightedIndex}>
                  <button
                    type="button"
                    className={`location-search__option ${
                      idx === highlightedIndex ? 'location-search__option--active' : ''
                    }`}
                    onClick={() => handleSelect(item)}
                  >
                    <span className="location-search__option-name">{item.name}</span>
                    {item.subtitle && (
                      <span className="location-search__option-region">{item.subtitle}</span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}

          <div className="location-search__attribution">
            Geocoding by Photon · &copy; OpenStreetMap contributors
          </div>
        </div>
      )}
    </div>
  );
}
