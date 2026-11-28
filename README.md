# Google Image Scraper
A library created to scrape Google Images.<br>
If you are looking for other image scrapers, JJLimmm has created image scrapers for Gettyimages, Shutterstock, and Bing. <br>
Visit their repo here: https://github.com/JJLimmm/Website-Image-Scraper

## Pre-requisites:
1. Google Chrome
2. Python3 packages (Pillow, Selenium, Requests)
3. Windows OS (Other OS is not tested)

## Setup:
1. Open command prompt
2. Clone this repository (or [download](https://github.com/ohyicong/Google-Image-Scraper/archive/refs/heads/master.zip))
    ```
    git clone https://github.com/ohyicong/Google-Image-Scraper
    ```
3. Install Dependencies
    ```
    pip install -r requirements.txt
    ```
4. Edit your desired parameters in main.py
    ```
    search_keys         = Strings that will be searched for
    number of images    = Desired number of images
    headless            = Chrome GUI behaviour. If True, there will be no GUI
    min_resolution      = Minimum desired image resolution
    max_resolution      = Maximum desired image resolution
    max_missed          = Maximum number of failed image grabs before program terminates. Increase this number to ensure large queries do not exit.
    number_of_workers   = Number of sectioned jobs created. Restricted to one worker per search term and thread.
    ```
4. Run the program
    ```
    python main.py
    ```

## Usage:
This project was created to bypass Google Chrome's new restrictions on web scraping from Google Images. 
To use it, define your desired parameters in main.py and run through the command line:
```
python main.py
```

## Youtube Video:
[![IMAGE ALT TEXT](https://github.com/ohyicong/Google-Image-Scraper/blob/master/youtube_thumbnail.PNG)](https://youtu.be/QZn_ZxpsIw4 "Google Image Scraper")


## IMPORTANT:
Although it says so in the video, this program will not run through VSCode. It must be run in the command line.

This program will install an updated webdriver automatically. There is no need to install your own.

### Please like, subscribe, and share if you found my project helpful! 

## Google Maps scraper (GoogleMapsScraper.py)
Reads the photos of one Google Maps business and of its competitors: businesses listed for the same Google category in the countries you choose. It uses Playwright, not the Selenium setup above, and writes one JSON file with photo addresses; it downloads nothing itself.
```
pip install playwright && playwright install chromium
python GoogleMapsScraper.py --link https://maps.app.goo.gl/... --countries "GB=United Kingdom;IE=Ireland" --quantity 30 --per 40 --min-photos 30 --topic drainage --out result.json
```
Used by the GMB Images page of the GBP Posts dashboard (gmb-poster's gmb_images.py). Everything tied to how Google Maps pages are built is in the SELECTORS block at the top of the file.
`--min-photos` skips competitors with fewer photos. `--topic` is what to search for; only businesses with that word in their Google category or name are kept (without it: only the same Google category).
